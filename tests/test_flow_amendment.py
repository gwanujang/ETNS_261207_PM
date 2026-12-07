"""개정 수집 → 확정 → 변경안 → 회귀 차단/의도된 변경 → 반영 → 재검수 → 롤백 (화면 경유)."""
import io
import json


def _item(conn, key):
    return conn.execute("SELECT * FROM amendment_items WHERE item_key LIKE ?", (f"%{key}%",)).fetchone()


def test_amendment_to_rollback(admin, conn, sample_xlsx):
    # 영향 문서 하나를 먼저 검수해 둔다
    p = sample_xlsx["연말정산_C001_2026.xlsx"]
    req = conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code='C001' LIMIT 1").fetchone()[0]
    r = admin.post("/inspections/upload", data={"_csrf": admin.tok, "request_no": req, "tax_year": "2026",
                                                "file": (io.BytesIO(p.read_bytes()), p.name)}, content_type="multipart/form-data")
    assert r.status_code == 302

    r = admin.post("/amendments/collect", data={"_csrf": admin.tok})
    assert r.status_code == 302
    assert admin.get("/amendments/", follow_redirects=True).status_code == 200
    it = _item(conn, "2212345")
    assert it is not None, [tuple(x) for x in conn.execute("SELECT item_key, stage FROM amendment_items")]
    assert _item(conn, "2207777")["stage"] == "closed"  # 대안반영폐기 → 종료
    assert it["stage"] == "passed"  # 공포됐지만 귀속연도 미확인 → 확정 아님
    assert admin.get(f"/amendments/{it['id']}").status_code == 200

    # 다시 수집해도 단계 알림은 늘지 않는다
    n1 = conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]
    admin.post("/amendments/collect", data={"_csrf": admin.tok})
    assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == n1

    r = admin.post(f"/amendments/{it['id']}/tax-year", data={"_csrf": admin.tok, "tax_year": "2026"})
    assert r.status_code == 302
    assert _item(conn, "2212345")["stage"] == "confirmed"

    # 확정 단계 진입 시 변경안이 자동 생성된다(수동 생성 요청은 중복이라 거절)
    row = conn.execute("SELECT id FROM rule_change_proposals WHERE item_id=?", (it["id"],)).fetchone()
    assert row is not None
    pid = row[0]
    r = admin.post(f"/amendments/{it['id']}/proposal", data={"_csrf": admin.tok})
    assert r.status_code == 302
    assert conn.execute("SELECT COUNT(*) FROM rule_change_proposals WHERE item_id=?", (it["id"],)).fetchone()[0] == 1
    assert admin.get(f"/proposals/{pid}").status_code == 200
    prop = conn.execute("SELECT * FROM rule_change_proposals WHERE id=?", (pid,)).fetchone()
    diff = json.loads(prop["diff"])
    assert any(d["rule_id"] == "YE-01" and d["param_key"] == "dep_income_limit" for d in diff)

    form = {"_csrf": admin.tok, "action": "approve"}
    for i, d in enumerate(diff):
        form[f"proposed_{i}"] = "" if d["proposed"] is None else json.dumps(d["proposed"])
        if d["include"]:
            form[f"include_{i}"] = "1"
        form[f"checked_{i}"] = "1"
        form[f"source_ref_{i}"] = d.get("source_ref") or "소득세법 제50조(가상 샘플)"
        form[f"source_url_{i}"] = ""
    r = admin.post(f"/proposals/{pid}/save", data=form)
    assert r.status_code == 302
    prop = conn.execute("SELECT * FROM rule_change_proposals WHERE id=?", (pid,)).fetchone()
    if prop["status"] == "blocked":
        run = conn.execute("SELECT * FROM regression_runs WHERE proposal_id=? ORDER BY id DESC", (pid,)).fetchone()
        fails = json.loads(run["failures"])
        assert fails, "차단인데 실패 목록이 없음"
        assert admin.get(f"/proposals/{pid}").status_code == 200
        form["expected"] = [f["key"] for f in fails if f.get("kind") != "spec"]
        r = admin.post(f"/proposals/{pid}/save", data=form)
        prop = conn.execute("SELECT * FROM rule_change_proposals WHERE id=?", (pid,)).fetchone()
    assert prop["status"] == "applied", prop["status"]
    active = conn.execute("SELECT * FROM rule_set_versions WHERE tax_year=2026 AND status='active'").fetchone()
    assert active["label"] != "TY2026-v1"
    val = conn.execute("SELECT value FROM rule_params WHERE rule_set_version_id=? AND rule_id='YE-01' AND param_key='dep_income_limit'",
                       (active["id"],)).fetchone()[0]
    assert json.loads(val) == json.loads(form[f"proposed_{[d['param_key'] for d in diff].index('dep_income_limit')}"])
    # 재검수 결과·ESRM 기록
    assert conn.execute("SELECT COUNT(*) FROM reinspect_results WHERE rule_set_version_id=?", (active["id"],)).fetchone()[0] >= 1
    assert conn.execute("SELECT COUNT(*) FROM esrm_outbox WHERE event_type='RULE_APPLIED'").fetchone()[0] >= 1
    assert admin.get("/rulesets/2026").status_code == 200

    # 롤백 = 새 버전
    v1 = conn.execute("SELECT id FROM rule_set_versions WHERE label='TY2026-v1'").fetchone()[0]
    r = admin.post(f"/rulesets/version/{v1}/rollback", data={"_csrf": admin.tok})
    assert r.status_code == 302
    cand = conn.execute("SELECT * FROM rule_set_versions WHERE tax_year=2026 ORDER BY id DESC").fetchone()
    assert cand["origin"] == "rollback"
    if cand["status"] == "blocked":  # 기대 결과가 개정값으로 갱신돼 있으므로 롤백도 회귀 게이트에 걸린다
        assert admin.get("/rulesets/2026").status_code == 200
        run = conn.execute("SELECT * FROM regression_runs WHERE candidate_version_id=? ORDER BY id DESC", (cand["id"],)).fetchone()
        keys = [f["key"] for f in json.loads(run["failures"]) if f.get("kind") != "spec"]
        r = admin.post(f"/rulesets/version/{cand['id']}/retest", data={"_csrf": admin.tok, "expected": keys})
        assert r.status_code == 302
    active2 = conn.execute("SELECT * FROM rule_set_versions WHERE tax_year=2026 AND status='active'").fetchone()
    assert active2["id"] not in (v1, active["id"]) and active2["origin"] == "rollback", dict(active2)
    val2 = conn.execute("SELECT value FROM rule_params WHERE rule_set_version_id=? AND rule_id='YE-01' AND param_key='dep_income_limit'",
                        (active2["id"],)).fetchone()[0]
    val1 = conn.execute("SELECT value FROM rule_params WHERE rule_set_version_id=? AND rule_id='YE-01' AND param_key='dep_income_limit'",
                        (v1,)).fetchone()[0]
    assert val2 == val1
    assert admin.get(f"/rulesets/2026?a={v1}&b={active['id']}").status_code == 200
    from app.services import settings_service
    settings_service.set_value(conn, "presentation_mode", True, "test")
    conn.commit()
    assert admin.get("/replay/as-of?date=2026-12-31").status_code == 200
