"""후보 기준 버전 마무리: 회귀 테스트 → 통과 시 활성화·알림·ESRM 기록·영향 문서 재검수 / 실패 시 차단."""
from app.db import loads, one
from app.services import audit, esrm_service, notify
from app.services.ruleset import regression, versions


def finalize(conn, version_id, accepted, actor, proposal_id=None, method="proposal"):
    from app.services import reinspect
    v = versions.get_version(conn, version_id)
    conn.execute("UPDATE rule_set_versions SET status='testing' WHERE id=?", (version_id,))
    run = regression.run(conn, version_id, proposal_id=proposal_id, accepted=accepted, actor=actor)
    if run["status"] != "passed":
        conn.execute("UPDATE rule_set_versions SET status='blocked' WHERE id=?", (version_id,))
        notify.send(conn, "regression_failed", f"회귀 테스트 실패 - {v['label']} 반영 차단",
                    f"실패 {run['failed']}건 / 전체 {run['total']}건. 기대 결과 갱신이 의도된 변경이면 변경안에서 표시 후 다시 승인하세요.",
                    link=f"/proposals/{proposal_id}" if proposal_id else f"/rulesets/{v['tax_year']}", target_role="admin")
        audit.log(conn, actor, "RULESET_BLOCKED", "rule_set_version", v["label"], {"regression_run": run["id"]})
        return {"status": "blocked", "version_id": version_id, "regression": run}
    prev_id, changed = versions.activate(conn, version_id, actor)
    regression.update_accepted_expectations(conn, run)
    v = versions.get_version(conn, version_id)
    _, _, rv = versions.load_snapshot(conn, version_id)
    params_changed = len(versions.diff(conn, prev_id, version_id)) if prev_id else 0
    audit.log(conn, actor, "RULESET_ACTIVATE", "rule_set_version", v["label"],
              {"origin": v["origin"], "changed_rules": changed, "previous": prev_id})
    esrm_service.record(conn, esrm_service.SYSTEM_REQUEST_NO, "RULE_APPLIED",
                        esrm_service.rule_applied_payload(v, changed, rv, actor, method, params_changed),
                        client_code="SYSTEM")
    notify.send(conn, "rule_applied", f"기준 반영: {v['label']}",
                f"변경 룰: {', '.join(changed) or '없음'} · 승인: {actor} · 회귀 테스트 통과({run['passed']}/{run['total']})",
                link=f"/rulesets/{v['tax_year']}")
    summary = reinspect.run_for_version(conn, version_id, changed, actor)
    return {"status": "applied", "version_id": version_id, "regression": run, "changed": changed, "reinspect": summary}


def rollback(conn, target_version_id, actor, accepted=None):
    """과거 버전 내용을 복제해 새 버전으로(회귀 테스트·재검수 포함).

    accepted=None(기본): 되돌리는 대상은 이미 승인·반영됐던 버전이므로, 회귀 결과가 그때로 돌아가는 차이는
    '의도된 변경'으로 처리하고 감사 로그에 남긴다(형식 오류는 그대로 막는다).
    """
    target = versions.get_version(conn, target_version_id)
    if accepted is None:
        accepted = [c["case_key"] for c in regression.cases_for(conn, target["tax_year"])]
        audit.log(conn, actor, "ROLLBACK_ACCEPT_DIFF", "rule_set_version", target["label"],
                  {"reason": "이전 승인 버전 복원: 회귀 결과 차이를 의도된 변경으로 처리", "cases": len(accepted)})
    current = versions.active_version(conn, target["tax_year"])
    if current and current["id"] == target_version_id:
        raise ValueError("현재 활성 버전입니다")
    changes = [{"rule_id": p["rule_id"], "param_key": p["param_key"], "value": loads(p["value"]), "unit": p["unit"],
                "source_ref": p["source_ref"], "source_url": p["source_url"], "source_doc": p["source_doc"],
                "is_sample": p["is_sample"], "verified_by": p["verified_by"]}
               for p in versions.param_rows(conn, target_version_id)]
    vid, changed = versions.create_version(conn, target["tax_year"], "rollback", current["id"] if current else None, changes,
                                           approved_by=actor, note=f"{target['label']}로 롤백", origin_ref=target_version_id)
    audit.log(conn, actor, "RULESET_ROLLBACK", "rule_set_version", target["label"], {"new_version_id": vid, "changed_rules": changed})
    return finalize(conn, vid, accepted, actor, method="rollback")


def retest(conn, version_id, accepted, actor):
    """차단된 후보 버전을 '의도된 변경' 표시 후 다시 회귀 테스트."""
    v = versions.get_version(conn, version_id)
    if v["status"] != "blocked":
        raise ValueError("차단된 버전만 다시 테스트할 수 있습니다")
    if version_id in versions.replaced_blocked_ids(conn):
        raise ValueError("같은 변경안을 다시 승인해 다른 버전으로 대체된 버전입니다")
    method = "rollback" if v["origin"] == "rollback" else "proposal"
    pid = v["origin_ref"] if v["origin"] in ("proposal", "auto_apply") else None
    result = finalize(conn, version_id, accepted, actor, proposal_id=pid, method=method)
    if pid:
        conn.execute("UPDATE rule_change_proposals SET status=? WHERE id=?",
                     ("applied" if result["status"] == "applied" else "blocked", pid))
    return result


def last_regression(conn, version_id):
    return one(conn, "SELECT * FROM regression_runs WHERE candidate_version_id=? ORDER BY id DESC LIMIT 1", (version_id,))
