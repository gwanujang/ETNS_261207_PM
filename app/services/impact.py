"""기준 변경의 두 축 상태와 영향 분석(v2.2 P5), 문서 마감과 정정 검토.

- 법령 상태(감지 → 후보 → 의결 → 확정 → 시행)는 개정 추적 단계(amendment_items.stage)를 그대로 쓴다.
- 시스템 반영 상태는 변경안(rule_change_proposals) 상태에서 계산한다. 법령이 확정돼도 시스템 반영은 따로 진행된다.
- 영향 분석: 반영 전에는 '영향 가능 문서'(같은 귀속연도·같은 룰을 쓴 문서)를, 반영 후에는 실제 재검수 결과를 고객사별로 모은다.
  예상 세액 변화는 오류 영향 금액 합계의 차이로, 참고용이다(세액을 다시 계산한 값이 아님).
- 마감된 문서는 재검수 결과로 덮어쓰지 않는다: 메모리에서만 새 기준으로 검사해 달라지면 '정정 검토 대상' 이슈를 만든다.
"""
from app.db import dumps, loads, now_str, one, rows
from app.services import access, audit, issues, notify
from app.services.ruleset import versions

LEGAL_STEPS = [("detected", "감지"), ("candidate", "후보"), ("passed", "의결"), ("confirmed", "확정"), ("effective", "시행")]
SYSTEM_STEPS = [("drafting", "변경안 작성"), ("review", "승인 대기"), ("testing", "회귀 테스트"), ("applied", "반영 완료")]
SYSTEM_LABEL = dict(SYSTEM_STEPS, waiting="법령 확정 전", held="반영 보류", none="해당 없음")

# 공식 출처(원천 코드별). 샘플 이벤트는 가상이라 링크를 걸지 않는다.
SOURCE_LINKS = {"assembly": ("국회 의안정보시스템", "https://likms.assembly.go.kr/bill/main.do"),
                "moleg": ("국가법령정보센터", "https://www.law.go.kr/")}


def system_status(conn, item):
    """→ {key, label, step(0~4), reason}. step은 SYSTEM_STEPS에서 끝난 단계 수."""
    p = one(conn, "SELECT * FROM rule_change_proposals WHERE item_id=? ORDER BY id DESC LIMIT 1", (item["id"],))
    if p is None:
        if item["stage"] == "closed":
            return {"key": "none", "label": SYSTEM_LABEL["none"], "step": 0, "reason": item.get("closed_reason"), "proposal": None}
        if item["stage"] in ("confirmed", "effective"):
            if item.get("hold_reason"):
                return {"key": "held", "label": SYSTEM_LABEL["held"], "step": 0, "reason": item["hold_reason"], "proposal": None}
            return {"key": "drafting", "label": SYSTEM_LABEL["drafting"], "step": 0, "reason": None, "proposal": None}
        # 법령 쪽 보류(예: 적용 귀속연도 미확인)는 시스템 반영 보류가 아니라 '법령 확정 전'
        return {"key": "waiting", "label": SYSTEM_LABEL["waiting"], "step": 0,
                "reason": item.get("hold_reason") or "법령이 확정되면 변경안을 만듭니다", "proposal": None}
    if p["status"] == "draft":
        return {"key": "review", "label": SYSTEM_LABEL["review"], "step": 1, "reason": None, "proposal": p}
    if p["status"] in ("approved", "testing"):
        return {"key": "testing", "label": SYSTEM_LABEL["testing"], "step": 2, "reason": None, "proposal": p}
    if p["status"] == "applied":
        return {"key": "applied", "label": SYSTEM_LABEL["applied"], "step": 4, "reason": None, "proposal": p}
    why = "회귀 테스트 실패로 차단" if p["status"] == "blocked" else f"변경안 반려{(': ' + p['note']) if p['note'] else ''}"
    return {"key": "held", "label": SYSTEM_LABEL["held"], "step": 2 if p["status"] == "blocked" else 1, "reason": why, "proposal": p}


def sources_for(conn, item):
    """공식 출처와 마지막 확인 시각. 샘플 이벤트면 sample=True(링크 없음)."""
    out = []
    for r in rows(conn, "SELECT s.code, MAX(r.fetched_at) AS checked_at, COUNT(*) AS n FROM law_raw_events r "
                        "JOIN law_sources s ON s.id=r.source_id WHERE r.item_id=? GROUP BY s.code", (item["id"],)):
        name, url = SOURCE_LINKS.get(r["code"], ("샘플 개정 이벤트(가상)", None))
        out.append({"code": r["code"], "name": name, "url": None if item["is_sample"] or r["code"] == "sample" else url,
                    "checked_at": r["checked_at"], "events": r["n"]})
    return out


def _employees(conn, document):
    from app.services import workspace
    try:
        doc, _p, _v = workspace.load_current(conn, document)
        return len({r.text("emp_no") for r in doc.rows("employees") if r.text("emp_no")})
    except Exception:   # 파일을 읽지 못하면 직원 수는 비워 둔다
        return None


def _impact_sum(conn, run_id):
    return conn.execute("SELECT COALESCE(SUM(impact_amount),0) FROM findings WHERE run_id=?", (run_id,)).fetchone()[0]


def for_item(conn, item, user):
    """영향 분석 표. user의 고객사 범위만 보인다."""
    st = system_status(conn, item)
    p = st["proposal"]
    tax_year = item["tax_year"] or item["tax_year_suggested"]
    out = {"tax_year": tax_year, "params": [], "rules": [], "clients": [], "mode": "none", "totals": {}}
    if p and p["status"] == "applied" and p["result_version_id"]:
        out["mode"] = "applied"
        out["params"] = versions.diff(conn, p["base_version_id"], p["result_version_id"])
        out["version"] = versions.get_version(conn, p["result_version_id"])
    elif p:
        out["mode"] = "proposed"
        out["params"] = [{"rule_id": d["rule_id"], "param_key": d["param_key"], "before": d.get("current"),
                          "after": d.get("proposed")} for d in loads(p["diff"], []) if d.get("include")]
    out["rules"] = sorted({d["rule_id"] for d in out["params"]} |
                          {l["rule_id"] for l in rows(conn, "SELECT rule_id FROM amendment_rule_links WHERE item_id=?", (item["id"],))})
    if not tax_year or not out["rules"] or tracker_history_only(item):
        return out
    by = {}

    def bucket(d):
        b = by.setdefault(d["client_code"], {"client_code": d["client_code"], "client_name": d.get("client_name") or d["client_code"],
                                             "documents": 0, "employees": 0, "changed_documents": 0, "added": 0, "removed": 0,
                                             "changed": 0, "impact_delta": 0, "closed_corrections": 0})
        return b

    if out["mode"] == "applied":
        scope, sargs = access.scope_sql(conn, user)
        for r in rows(conn, "SELECT r.*, d.client_code, m.client_name FROM reinspect_results r JOIN documents d ON d.id=r.document_id "
                            "LEFT JOIN esrm_mock_requests m ON m.request_no=d.esrm_request_no "
                            "WHERE r.rule_set_version_id=? AND d.deleted_at IS NULL" + scope, (p["result_version_id"], *sargs)):
            diff = loads(r["diff"], {})
            b = bucket(r)
            b["documents"] += 1
            # P5 이전 재검수 기록에는 직원 수·영향 금액이 없어서 문서와 검수 결과에서 다시 계산한다
            if diff.get("employees") is None:
                diff["employees"] = _employees(conn, one(conn, "SELECT * FROM documents WHERE id=?", (r["document_id"],)))
            if diff.get("impact_delta") is None and r["new_run_id"] != r["prev_run_id"]:
                diff["impact_delta"] = _impact_sum(conn, r["new_run_id"]) - _impact_sum(conn, r["prev_run_id"])
            b["employees"] += diff.get("employees") or 0
            b["changed_documents"] += 1 if r["changed"] else 0
            for k in ("added", "removed", "changed"):
                b[k] += len(diff.get(k) or [])
            b["impact_delta"] += diff.get("impact_delta") or 0
            b["closed_corrections"] += 1 if diff.get("closed") and r["changed"] else 0
    else:
        from app.services import reinspect
        for d, _last in reinspect.affected_documents(conn, tax_year, out["rules"]):
            if not access.can_see_client(conn, user, d["client_code"]):
                continue
            m = one(conn, "SELECT client_name FROM esrm_mock_requests WHERE request_no=?", (d["esrm_request_no"],))
            b = bucket(dict(d, client_name=m["client_name"] if m else None))
            b["documents"] += 1
            b["employees"] += _employees(conn, d) or 0
            b["closed_corrections"] += 1 if d["closed_at"] else 0
    out["clients"] = sorted(by.values(), key=lambda b: b["client_code"])
    out["totals"] = {k: sum(b[k] for b in out["clients"]) for k in
                     ("documents", "employees", "changed_documents", "added", "removed", "changed", "impact_delta", "closed_corrections")}
    return out


def tracker_history_only(item):
    from app.services import tracker
    return tracker.is_history_only(item)


# ── 마감 문서 ─────────────────────────────────────────────
def check_closed(conn, document, prev_run, version, changed_rules, actor):
    """마감 문서: 저장된 검수 결과는 그대로 두고, 지금 파일을 이전·새 기준으로 메모리에서만 검사해 비교한다.
    달라졌으면 '정정 검토 대상' 이슈(문서 단위, 관리자 검토)를 만든다. → reinspect_results에 넣을 diff."""
    from app.services import reinspect, workspace
    doc, _p, _v = workspace.load_current(conn, document)
    before, _m = workspace.evaluate_doc(conn, document, doc, prev_run["rule_set_version_id"])
    after, _m = workspace.evaluate_doc(conn, document, doc, version["id"])
    as_rows = lambda fs: [{"rule_id": f["rule_id"], "cell": f["cell"], "suggested_value": dumps(f["suggested"])} for f in fs]
    diff = reinspect.compare(as_rows(before), as_rows(after))
    diff["closed"] = True
    diff["impact_delta"] = sum(f["impact"] or 0 for f in after) - sum(f["impact"] or 0 for f in before)
    diff["employees"] = len({r.text("emp_no") for r in doc.rows("employees") if r.text("emp_no")})
    changed = bool(diff["added"] or diff["removed"] or diff["changed"])
    sig = lambda d: tuple(tuple(sorted((x["rule_id"], x["cell"]) for x in d.get(k) or [])) for k in ("added", "removed", "changed"))
    last = one(conn, "SELECT diff FROM reinspect_results WHERE document_id=? AND created_at>=? ORDER BY id DESC LIMIT 1",
               (document["id"], document["closed_at"] or ""))       # 다시 마감했으면 그 뒤 것만 비교
    same = bool(last) and sig(loads(last["diff"], {})) == sig(diff)
    if changed and same:
        # 마감 결과와의 차이가 직전과 같다(이번 기준 변경은 이 문서에 새 영향 없음) → 정정 검토를 새로 만들지 않고 기준 버전만 갱신
        cur = latest_correction(conn, document["id"])
        if cur:
            conn.execute("UPDATE issues SET last_version_id=?, cell=? WHERE id=?", (version["id"], version["label"], cur["id"]))
        return diff, False
    if changed:
        create_correction(conn, document, version, diff, changed_rules, actor)
    return diff, changed


def latest_correction(conn, document_id):
    """열려 있는 정정 검토 중 가장 최근 것(문서마다 하나만 본다)."""
    return one(conn, "SELECT * FROM issues WHERE document_id=? AND rule_id=? AND status IN (%s) ORDER BY id DESC LIMIT 1"
               % ",".join("?" * len(issues.UNFINISHED)), (document_id, issues.CORRECTION_RULE, *sorted(issues.UNFINISHED)))


def collapse_corrections(conn, document_id, actor="system"):
    """예전에 기준 버전마다 쌓인 정정 검토를 가장 최근 하나로 합친다(나머지는 '대체됨'으로 닫음)."""
    keep = latest_correction(conn, document_id)
    if not keep:
        return 0
    old = rows(conn, "SELECT id, status FROM issues WHERE document_id=? AND rule_id=? AND id<>? AND status IN (%s)"
               % ",".join("?" * len(issues.UNFINISHED)),
               (document_id, issues.CORRECTION_RULE, keep["id"], *sorted(issues.UNFINISHED)))
    for r in old:
        conn.execute("UPDATE issues SET status='resolved', resolved_at=?, resolved_by=? WHERE id=?", (now_str(), actor, r["id"]))
        issues._event(conn, r["id"], actor, "resolved", r["status"], "resolved", {"by": "superseded", "by_issue": keep["id"]})
    return len(old)


def create_correction(conn, document, version, diff, changed_rules, actor):
    key = f"{issues.CORRECTION_RULE}|{version['label']}"
    ts = now_str()
    cur = conn.execute(
        "INSERT OR IGNORE INTO issues(document_id, issue_key, rule_id, stage, sheet_key, cell, emp_masked, emp_hash, verdict, "
        "owner, status, first_seen_at, last_seen_at, last_version_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (document["id"], key, issues.CORRECTION_RULE, 2, "document", version["label"], None, None, "suspected", "admin", "open",
         ts, ts, version["id"]))
    if cur.rowcount != 1:
        return None
    iid = one(conn, "SELECT id FROM issues WHERE document_id=? AND issue_key=?", (document["id"], key))["id"]
    collapse_corrections(conn, document["id"], actor)
    detail = {"version": version["label"], "rules": changed_rules, "added": len(diff["added"]), "removed": len(diff["removed"]),
              "changed": len(diff["changed"]), "impact_delta": diff["impact_delta"]}
    issues._event(conn, iid, actor, "detected", None, "open", detail)
    audit.log(conn, actor, "CORRECTION_REVIEW", "document", document["id"], detail)
    notify.send(conn, "correction", f"마감 문서 정정 검토: {document['original_name']}",
                f"{version['label']} 반영으로 결과가 달라집니다 · 새 오류 {detail['added']} · 사라진 오류 {detail['removed']} · "
                f"제안 값 변경 {detail['changed']}. 마감 결과는 바뀌지 않았습니다.", link=f"/work/{document['id']}")
    return iid


def corrections(conn, document_id):
    out = rows(conn, "SELECT * FROM issues WHERE document_id=? AND rule_id=? ORDER BY id DESC", (document_id, issues.CORRECTION_RULE))
    for r in out:
        ev = one(conn, "SELECT detail FROM issue_events WHERE issue_id=? AND kind='detected' ORDER BY id LIMIT 1", (r["id"],))
        r["detail"] = loads(ev["detail"], {}) if ev else {}
        r["status_label"] = issues.STATUS.get(r["status"], r["status"])
    return out


class CloseError(Exception):
    pass


def close_document(conn, document, actor, force=False):
    if document["closed_at"]:
        raise CloseError("이미 마감된 문서입니다")
    left = conn.execute("SELECT COUNT(*) FROM issues WHERE document_id=? AND status IN (%s)" %
                        ",".join("?" * len(issues.UNFINISHED)), (document["id"], *sorted(issues.UNFINISHED))).fetchone()[0]
    if left and not force:
        raise CloseError(f"끝나지 않은 오류가 {left}건 있습니다. 그래도 마감하려면 사유를 적어 주세요")
    conn.execute("UPDATE documents SET closed_at=?, closed_by=? WHERE id=?", (now_str(), actor, document["id"]))
    audit.log(conn, actor, "DOCUMENT_CLOSE", "document", document["id"], {"unfinished": left})
    return left


def request_unlock(conn, document, actor, reason):
    """담당자: 마감된 문서의 마감 해제를 관리자에게 요청한다(재검수 파일 도착 등). 관리자 첫 화면 '결정 대기'에 올라간다."""
    if not document["closed_at"]:
        raise CloseError("마감되지 않은 문서입니다")
    reason = (reason or "").strip()[:500]
    if not reason:
        raise CloseError("마감 해제가 필요한 이유를 적어 주세요")
    if document.get("unlock_requested_at"):
        return False
    conn.execute("UPDATE documents SET unlock_requested_at=?, unlock_requested_by=?, unlock_reason=? WHERE id=?",
                 (now_str(), actor, reason, document["id"]))
    audit.log(conn, actor, "DOCUMENT_UNLOCK_REQUEST", "document", document["id"], {"reason": reason})
    notify.send(conn, "unlock_request", f"마감 해제 요청: {document['original_name']}", f"{actor} · {reason}",
                link=f"/work/{document['id']}", target_role="admin")
    return True


def reopen_document(conn, document, actor, reason, rerun=False):
    """관리자: 마감 해제. rerun이면 지금 활성 기준으로 다시 검수하고, 열린 정정 검토 이슈를 '해결'로 닫는다."""
    if not document["closed_at"]:
        raise CloseError("마감되지 않은 문서입니다")
    if not (reason or "").strip():
        raise CloseError("마감 해제 사유를 적어 주세요")
    conn.execute("UPDATE documents SET closed_at=NULL, closed_by=NULL, unlock_requested_at=NULL, unlock_requested_by=NULL, "
                 "unlock_reason=NULL WHERE id=?", (document["id"],))
    audit.log(conn, actor, "DOCUMENT_REOPEN", "document", document["id"], {"reason": reason, "rerun": bool(rerun)})
    if rerun:
        from app.services import workspace
        workspace.recheck(conn, dict(document, closed_at=None), actor)
        for r in rows(conn, "SELECT id, status FROM issues WHERE document_id=? AND rule_id=? AND status IN (%s)" %
                      ",".join("?" * len(issues.UNFINISHED)), (document["id"], issues.CORRECTION_RULE, *sorted(issues.UNFINISHED))):
            conn.execute("UPDATE issues SET status='resolved', resolved_at=?, resolved_by=? WHERE id=?", (now_str(), actor, r["id"]))
            issues._event(conn, r["id"], actor, "resolved", r["status"], "resolved", {"by": "reopen_rerun", "reason": reason})
