"""룰 변경안: 확정 개정 → 초안(구조화 값 / LLM / 템플릿) → 관리자 확인·승인 → 회귀 테스트 → 반영.

LLM은 초안 제안만 한다. 제안 값마다 관리자 '확인' 체크가 있어야 승인할 수 있고, 근거가 비면 승인 불가.
"""
import json

import jsonschema

from app.adapters.llm import NullLlmClient, get_client
from app.db import dumps, loads, now_str, one, rows
from app.services import audit, notify, privacy, settings_service
from app.services.ruleset import apply as applier
from app.services.ruleset import versions
from config.settings import load_schema


class ProposalError(Exception):
    pass


LLM_SYSTEM = ("너는 세법 개정 내용을 기준 DB 파라미터 변경안 초안으로 옮기는 보조자다. 주어진 신구 조문과 현재 파라미터만 근거로, "
              "JSON 배열만 출력하라. 각 원소는 rule_id, param_key, proposed, source_ref, rationale 필드를 가진다. "
              "조문에서 수치를 확인할 수 없으면 해당 항목을 출력하지 마라. 추측하지 마라.")


def _llm_draft(conn, item, targets, current):
    s = settings_service.get_all(conn)
    client = get_client(s.get("llm_enabled"), s.get("llm_model"))
    if isinstance(client, NullLlmClient):
        return {}
    prompt = privacy.strip_pii(json.dumps({
        "법령": item["law_name"], "개정요지": item["summary"], "신구조문": loads(item["old_new"], []),
        "대상 파라미터": [{"rule_id": r, "param_key": k, "현재값": current.get(r, {}).get(k)} for r, k in targets],
    }, ensure_ascii=False))
    text = client.complete(LLM_SYSTEM, prompt, max_tokens=2000)
    if not text:
        return {}
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    try:
        data = json.loads(text)
        jsonschema.validate(data, load_schema("proposal_diff"))
    except (ValueError, jsonschema.ValidationError):
        return {}
    allowed = set(targets)
    return {(d["rule_id"], d["param_key"]): d for d in data if (d["rule_id"], d["param_key"]) in allowed}


def create_for_item(conn, item_id, actor="system"):
    item = one(conn, "SELECT * FROM amendment_items WHERE id=?", (item_id,))
    if item["stage"] not in ("confirmed", "effective") or not item["tax_year"]:
        raise ProposalError("확정 단계(공포일·시행일·적용 귀속연도 확인) 항목만 변경안을 만들 수 있습니다")
    if one(conn, "SELECT id FROM rule_change_proposals WHERE item_id=? AND tax_year=? AND status<>'rejected'",
           (item_id, item["tax_year"])):
        return None
    base = versions.active_version(conn, item["tax_year"])
    if base is None:
        notify.send(conn, "proposal", f"변경안 생성 불가: {item['tax_year']} 귀속연도 기준 세트 없음", item["title"],
                    link=f"/amendments/{item_id}", target_role="admin")
        return None
    params, meta, _ = versions.load_snapshot(conn, base["id"])
    targets = [(l["rule_id"], l["param_key"]) for l in
               rows(conn, "SELECT rule_id, param_key FROM amendment_rule_links WHERE item_id=? ORDER BY rule_id, param_key", (item_id,))]
    structured = {(c["rule_id"], c["param_key"]): c for c in (loads(item["structured_changes"], []) or [])
                  if isinstance(c, dict) and "rule_id" in c}
    need_llm = [t for t in targets if t not in structured]
    llm = _llm_draft(conn, item, need_llm, params) if need_llm else {}
    articles = ", ".join(loads(item["articles"], []))
    diff = []
    for rid, key in targets:
        cur = params.get(rid, {}).get(key)
        m = meta.get((rid, key))
        if (rid, key) in structured:
            prop, origin, why = structured[(rid, key)]["value"], "structured", "신구법 비교 원천의 구조화 값"
        elif (rid, key) in llm:
            prop, origin, why = llm[(rid, key)]["proposed"], "llm", llm[(rid, key)]["rationale"]
        else:
            prop, origin, why = None, "template", "원문 확인 후 값 입력 필요"
        diff.append({"rule_id": rid, "param_key": key, "current": cur, "proposed": prop, "origin": origin,
                     "rationale": why, "include": prop is not None and prop != cur, "checked": False,
                     "source_ref": articles or (m["source_ref"] if m else ""),
                     "source_url": "", "promulgation_no": item["promulgation_no"]})
    drafter = "structured" if all(d["origin"] == "structured" for d in diff if d["include"]) and any(d["include"] for d in diff) \
        else ("llm" if any(d["origin"] == "llm" for d in diff) else "template")
    cur = conn.execute(
        "INSERT INTO rule_change_proposals(item_id, tax_year, base_version_id, kind, status, drafter, diff, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (item_id, item["tax_year"], base["id"], "amendment", "draft", drafter, dumps(diff), now_str()))
    pid = cur.lastrowid
    audit.log(conn, actor, "PROPOSAL_CREATE", "proposal", pid, {"item_id": item_id, "drafter": drafter, "entries": len(diff)})
    notify.send(conn, "proposal", f"룰 변경안 검토 요청: {item['title']}",
                f"{item['tax_year']} 귀속연도 · 대상 파라미터 {len(diff)}개 · 초안: {drafter}", link=f"/proposals/{pid}",
                target_role="admin")
    if settings_service.get(conn, "auto_apply_enabled") and drafter == "structured":
        _auto_apply(conn, pid)
    return pid


def _auto_apply(conn, pid):
    p = get(conn, pid)
    diff = p["diff_obj"]
    for d in diff:
        if d["include"]:
            d["checked"] = True
    conn.execute("UPDATE rule_change_proposals SET diff=? WHERE id=?", (dumps(diff), pid))
    result = approve(conn, pid, "system(자동 반영)", origin="auto_apply")
    if result.get("status") == "applied":
        notify.send(conn, "auto_applied", "기준 자동 반영 - 사후 확인 요청(24시간 내)",
                    f"변경안 #{pid}가 구조화 원천 값으로 자동 반영되었습니다. 내용을 확인하세요.", link=f"/proposals/{pid}",
                    target_role="admin")


def create_verification(conn, tax_year, entries, actor, note=None):
    """샘플값 검증 처리용 변경안: 값은 그대로(또는 수정), 공식 출처 입력 후 is_sample=0."""
    base = versions.active_version(conn, tax_year)
    params, meta, _ = versions.load_snapshot(conn, base["id"])
    diff = []
    for rid, key in entries:
        m = meta.get((rid, key))
        if m is None:
            continue
        diff.append({"rule_id": rid, "param_key": key, "current": params[rid][key], "proposed": params[rid][key],
                     "origin": "verification", "rationale": "샘플값 검증(공식 출처 확인)", "include": True, "checked": False,
                     "source_ref": m["source_ref"], "source_url": m["source_url"] or "", "promulgation_no": None})
    cur = conn.execute(
        "INSERT INTO rule_change_proposals(tax_year, base_version_id, kind, status, drafter, diff, note, created_at) VALUES (?,?,?,?,?,?,?,?)",
        (tax_year, base["id"], "verify", "draft", "template", dumps(diff), note, now_str()))
    audit.log(conn, actor, "PROPOSAL_CREATE", "proposal", cur.lastrowid, {"kind": "verify", "entries": len(diff)})
    return cur.lastrowid


def get(conn, pid):
    p = one(conn, "SELECT * FROM rule_change_proposals WHERE id=?", (pid,))
    if p:
        p["diff_obj"] = loads(p["diff"], [])
        p["expected_obj"] = loads(p["expected_updates"], [])
        p["item"] = one(conn, "SELECT * FROM amendment_items WHERE id=?", (p["item_id"],)) if p["item_id"] else None
        p["runs"] = rows(conn, "SELECT * FROM regression_runs WHERE proposal_id=? ORDER BY id DESC", (pid,))
        for r in p["runs"]:
            r["failures_obj"] = loads(r["failures"], [])
    return p


def update(conn, pid, entries, expected_updates, actor):
    """entries: [{index, proposed(JSON 텍스트 또는 값), include, checked, source_ref, source_url}]"""
    p = get(conn, pid)
    if p["status"] not in ("draft", "blocked"):
        raise ProposalError("검토 중(초안·차단) 상태에서만 수정할 수 있습니다")
    diff = p["diff_obj"]
    for e in entries:
        d = diff[e["index"]]
        if "proposed" in e:
            d["proposed"] = e["proposed"]
            if d["origin"] in ("llm", "template") and e.get("edited"):
                d["origin"] = "admin"
        for k in ("include", "checked", "source_ref", "source_url"):
            if k in e:
                d[k] = e[k]
    cur = conn.execute("UPDATE rule_change_proposals SET diff=?, expected_updates=?, status='draft' "
                       "WHERE id=? AND status IN ('draft','blocked')",
                       (dumps(diff), dumps(sorted(set(expected_updates))), pid))
    if not cur.rowcount:  # 같은 변경안을 동시에 두 번 제출(더블 클릭 등)한 경우: 먼저 처리된 쪽을 지킨다
        raise ProposalError("이미 처리 중이거나 처리된 변경안입니다. 화면을 새로고침하세요.")
    audit.log(conn, actor, "PROPOSAL_EDIT", "proposal", pid, {"entries": len(entries), "expected_updates": len(expected_updates)})


def approve(conn, pid, actor, origin="proposal"):
    p = get(conn, pid)
    if p["status"] not in ("draft", "blocked"):
        raise ProposalError("이미 처리된 변경안입니다")
    included = [d for d in p["diff_obj"] if d.get("include")]
    if not included:
        raise ProposalError("반영할 항목이 없습니다")
    for d in included:
        if d.get("proposed") is None:
            raise ProposalError(f"{d['rule_id']}.{d['param_key']}: 제안 값이 비어 있습니다")
        if not d.get("checked"):
            raise ProposalError(f"{d['rule_id']}.{d['param_key']}: 제안 값 '확인' 체크가 필요합니다")
        if not (d.get("source_ref") or "").strip():
            raise ProposalError(f"{d['rule_id']}.{d['param_key']}: 근거(조문·공포번호)를 입력해야 합니다")
    cur = conn.execute("UPDATE rule_change_proposals SET status='testing' WHERE id=? AND status IN ('draft','blocked')", (pid,))
    if not cur.rowcount:
        raise ProposalError("이미 처리 중이거나 처리된 변경안입니다. 화면을 새로고침하세요.")
    base = versions.active_version(conn, p["tax_year"])
    changes = [{"rule_id": d["rule_id"], "param_key": d["param_key"], "value": d["proposed"],
                "source_ref": d["source_ref"] + (f" / {d['promulgation_no']}" if d.get("promulgation_no") else ""),
                "source_url": d.get("source_url") or "", "is_sample": 0, "verified_by": actor} for d in included]
    vid, changed = versions.create_version(conn, p["tax_year"], origin, base["id"], changes, approved_by=actor,
                                           note=f"변경안 #{pid}", origin_ref=pid)
    conn.execute("UPDATE rule_change_proposals SET status='testing', reviewed_by=?, reviewed_at=?, result_version_id=? WHERE id=?",
                 (actor, now_str(), vid, pid))
    audit.log(conn, actor, "PROPOSAL_APPROVE", "proposal", pid, {"version_id": vid, "changed_rules": changed})
    result = applier.finalize(conn, vid, p["expected_obj"], actor, proposal_id=pid,
                              method="auto_apply" if origin == "auto_apply" else "proposal")
    conn.execute("UPDATE rule_change_proposals SET status=? WHERE id=?",
                 ("applied" if result["status"] == "applied" else "blocked", pid))
    return result


def reject(conn, pid, actor, note=""):
    p = get(conn, pid)
    if p["status"] not in ("draft", "blocked"):
        raise ProposalError("이미 처리된 변경안입니다")
    conn.execute("UPDATE rule_change_proposals SET status='rejected', reviewed_by=?, reviewed_at=?, note=? WHERE id=?",
                 (actor, now_str(), note, pid))
    audit.log(conn, actor, "PROPOSAL_REJECT", "proposal", pid, {"note": note})


def list_all(conn, status=None):
    sql = ("SELECT p.*, i.title AS item_title FROM rule_change_proposals p LEFT JOIN amendment_items i ON i.id=p.item_id")
    args = []
    if status:
        sql += " WHERE p.status=?"
        args.append(status)
    return rows(conn, sql + " ORDER BY p.id DESC", args)
