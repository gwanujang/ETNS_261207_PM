"""영향 문서 재검수: 기준 새 버전이 활성화되면 같은 귀속연도 문서를 원본 기준으로 다시 검수하고 결과가 달라진 문서만 알린다."""
from datetime import datetime, timedelta

from app.db import dumps, loads, now_dt, now_str, one, rows
from app.services import esrm_service, notify, settings_service
from app.services.fixing.fixer import reverted_ids
from app.services.inspection import engine
from app.services.ruleset import versions


def _key(f):
    return (f["rule_id"], f["cell"])


def compare(prev_findings, new_findings):
    a = {_key(f): f for f in prev_findings}
    b = {_key(f): f for f in new_findings}
    added = [k for k in b if k not in a]
    removed = [k for k in a if k not in b]
    changed = [k for k in b if k in a and a[k]["suggested_value"] != b[k]["suggested_value"]]
    fmt = lambda ks: [{"rule_id": k[0], "cell": k[1]} for k in sorted(ks)]
    return {"added": fmt(added), "removed": fmt(removed), "changed": fmt(changed)}


def affected_documents(conn, tax_year, changed_rules):
    days = int(settings_service.get(conn, "reinspect_window_days") or 90)
    since = (now_dt() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    out = []
    for d in rows(conn, "SELECT * FROM documents WHERE tax_year=? AND uploaded_at>=? AND deleted_at IS NULL ORDER BY id", (tax_year, since)):
        last = engine.latest_run(conn, d["id"])
        if last is None:
            continue
        snap = loads(last["rule_snapshot"], {}).get("rules", {})
        used = [r for r in changed_rules if r in snap]       # 직전 검수에 쓰인 룰의 기준이 바뀜
        added = [r for r in changed_rules if r not in snap]  # 그때 없던 룰이 새로 생김
        if used or added:
            out.append((d, last))
    return out


def _carry_over(conn, document_id, new_run_id, prev_run_id=None):
    """이미 반영된 수정(되돌리지 않은 것) 중 새 결과와 같은 셀·같은 값은 '수정됨'으로 이어받고, 근거가 사라진 수정은 목록으로 돌려준다."""
    rev = reverted_ids(conn, document_id)
    applied = {}
    for ch in rows(conn, "SELECT * FROM change_log WHERE document_id=? AND method<>'revert' ORDER BY id", (document_id,)):
        if ch["id"] not in rev:
            applied[(ch["sheet"], ch["cell"])] = ch
    new = {(f["sheet"], f["cell"]): f for f in engine.run_findings(conn, new_run_id)}
    still_valid, invalid = [], []
    for k, ch in applied.items():
        f = new.get(k)
        if f and f["suggested_value"] == ch["new_value"]:
            conn.execute("UPDATE findings SET status='fixed', decided_by=?, decided_at=? WHERE id=?",
                         ("이전 수정 반영", now_str(), f["id"]))
            still_valid.append({"sheet": k[0], "cell": k[1]})
        elif f is None:
            invalid.append({"sheet": k[0], "cell": k[1], "change_id": ch["id"], "rule_id": ch["rule_id"]})
    # 이전 실행에서 '건너뜀'으로 결정한 오류는 같은 룰·셀·제안 값이면 결정을 이어받는다
    if prev_run_id:
        skipped = {(f["rule_id"], f["sheet"], f["cell"], f["suggested_value"]): f
                   for f in engine.run_findings(conn, prev_run_id) if f["status"] == "skipped"}
        for f in new.values():
            p = skipped.get((f["rule_id"], f["sheet"], f["cell"], f["suggested_value"]))
            if p and f["status"] == "pending":
                conn.execute("UPDATE findings SET status='skipped', decided_by=?, decided_at=? WHERE id=?",
                             (p["decided_by"] or "이전 결정", now_str(), f["id"]))
    return still_valid, invalid


def run_for_version(conn, version_id, changed_rules, actor="system"):
    v = versions.get_version(conn, version_id)
    job = conn.execute("INSERT INTO jobs(job_type, status, params, started_at) VALUES ('reinspect','running',?,?)",
                       (dumps({"version": v["label"], "rules": changed_rules}), now_str())).lastrowid
    docs = affected_documents(conn, v["tax_year"], changed_rules) if changed_rules else []
    changed_docs = 0
    from app.services import impact
    for d, prev in docs:
        if d["closed_at"]:
            # 마감 문서: 결과를 덮어쓰지 않고(새 검수 실행 없음) 달라지면 '정정 검토 대상' 이슈만 만든다
            diff, is_changed = impact.check_closed(conn, d, prev, v, changed_rules, actor)
            conn.execute("INSERT INTO reinspect_results(rule_set_version_id, document_id, prev_run_id, new_run_id, changed, diff, notified, "
                         "created_at) VALUES (?,?,?,?,?,?,?,?)",
                         (version_id, d["id"], prev["id"], prev["id"], 1 if is_changed else 0, dumps(diff), 1 if is_changed else 0, now_str()))
            changed_docs += 1 if is_changed else 0
            continue
        new = engine.run_inspection(conn, d["id"], actor=actor, trigger="rule_update", parent_run_id=prev["id"],
                                    version_id=version_id, record_esrm=False)
        diff = compare(engine.run_findings(conn, prev["id"]), engine.run_findings(conn, new["id"]))
        valid, invalid = _carry_over(conn, d["id"], new["id"], prev["id"])
        diff["applied_still_valid"], diff["applied_without_basis"] = valid, invalid
        diff["impact_delta"] = impact._impact_sum(conn, new["id"]) - impact._impact_sum(conn, prev["id"])
        diff["employees"] = impact._employees(conn, d)
        is_changed = new["result_hash"] != prev["result_hash"]
        conn.execute("INSERT INTO reinspect_results(rule_set_version_id, document_id, prev_run_id, new_run_id, changed, diff, notified, created_at) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (version_id, d["id"], prev["id"], new["id"], 1 if is_changed else 0, dumps(diff), 1 if is_changed else 0, now_str()))
        if is_changed:
            changed_docs += 1
            from app.services import workspace
            workspace.state(conn, d, actor)      # 오류 추적(이슈)을 새 결과에 맞춘다 → 문서를 열기 전에도 급한 순서에 '세법 변경 재검토'로 보인다
            notify.send(conn, "reinspect_diff", f"기준 변경으로 검수 결과가 달라진 문서: {d['original_name']}",
                        f"ESRM {d['esrm_request_no']} · 새 오류 {len(diff['added'])} · 사라진 오류 {len(diff['removed'])} · "
                        f"제안 값 변경 {len(diff['changed'])} · 근거가 사라진 기존 수정 {len(invalid)}",
                        link=f"/inspections/{new['run_code']}")
        esrm_service.record(conn, d["esrm_request_no"], "IMPACT_REINSPECTED", {
            "run_code": new["run_code"], "document_ref": d["id"], "tax_year": d["tax_year"], "ruleset_version": v["label"],
            "rule_versions": {r: loads(new["rule_snapshot"], {})["rules"].get(r, 1) for r in changed_rules},
            "counts": {"findings": new["finding_count"], "added": len(diff["added"]), "removed": len(diff["removed"]),
                       "changed": len(diff["changed"])},
            "changed": bool(is_changed), "approver": actor}, client_code=d["client_code"])
    summary = {"documents": len(docs), "changed_documents": changed_docs}
    conn.execute("UPDATE jobs SET status='done', result=?, finished_at=? WHERE id=?", (dumps(summary), now_str(), job))
    return summary


def results_for_version(conn, version_id):
    out = rows(conn, "SELECT r.*, d.original_name, d.esrm_request_no, n.run_code FROM reinspect_results r "
                     "JOIN documents d ON d.id=r.document_id JOIN inspection_runs n ON n.id=r.new_run_id "
                     "WHERE r.rule_set_version_id=? ORDER BY r.id", (version_id,))
    for r in out:
        r["diff_obj"] = loads(r["diff"], {})
    return out


def result_for_run(conn, run_id):
    r = one(conn, "SELECT * FROM reinspect_results WHERE new_run_id=?", (run_id,))
    if r:
        r["diff_obj"] = loads(r["diff"], {})
    return r
