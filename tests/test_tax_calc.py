"""세액 계산 검증(YE-16~20)과 부양가족 수정 → 정산결과 연쇄 재계산."""
import io
import re

from app.services.inspection import engine
from app.services.inspection.checks import bracket
from app.services.inspection.document import document_from_dict
from app.services.ruleset import regression, versions

EMP = {"client_code": "C900", "emp_no": "T001", "name": "가상직원", "rrn": "800101-1000001", "tax_year": 2026}
SELF = {"emp_no": "T001", "relation": "0", "rrn": "800101-1000001", "basic": "Y"}


def _snapshot(conn, tax_year=2026):
    v = versions.active_version(conn, tax_year)
    return versions.load_snapshot(conn, v["id"])


def _eval(conn, data, tax_year=2026):
    params, meta, rv = _snapshot(conn, tax_year)
    data = dict(data)
    data.setdefault("employees", [EMP])
    return engine.evaluate(document_from_dict(data, tax_year), params, meta, rv, engine.rules_meta(conn),
                           prior_params=None, other_dependents={})


def _legal_row(conn, gross, deps, tax_year=2026):
    """시드 기준으로 맞게 계산한 정산결과 한 행(테스트용, 수치는 기준 DB에서만 읽음)."""
    p = _snapshot(conn, tax_year)[0]
    earned = min(bracket(gross, p["YE-16"]["earned_ded_brackets"]), p["YE-16"]["earned_ded_cap"])
    personal = p["YE-17"]["basic_amount"] * sum(1 for d in deps if d["basic"] == "Y")
    base = gross - earned - personal
    calc = bracket(base, p["YE-18"]["tax_rate_brackets"])
    ec = min(bracket(calc, p["YE-19"]["earned_credit_brackets"]), bracket(gross, p["YE-19"]["earned_credit_limits"]))
    decided = calc - ec
    return {"emp_no": "T001", "gross": gross, "earned_deduction": earned, "personal_total": personal,
            "income_ded_total": earned + personal, "tax_base": base, "calc_tax": calc, "earned_credit": ec,
            "child_credit": 0, "credit_total": ec, "decided_tax": decided, "prepaid_tax": decided, "settle_tax": 0}


def test_params_live_in_rule_db(conn):
    params = _snapshot(conn)[0]
    for rid, key in (("YE-16", "earned_ded_brackets"), ("YE-17", "basic_amount"), ("YE-18", "tax_rate_brackets"),
                     ("YE-19", "earned_credit_limits"), ("YE-20", "child_credit_amounts")):
        assert params[rid][key], (rid, key)
    assert regression.check_param_spec(params) == []
    bad = {"YE-18": {"tax_rate_brackets": [{"over": 10, "base": 0, "rate": 0.1}, {"over": 5, "base": 0, "rate": 0.2}]}}
    assert regression.check_param_spec(bad)


def test_bracket_values_from_seed(conn):
    p = _snapshot(conn)[0]
    assert min(bracket(50_000_000, p["YE-16"]["earned_ded_brackets"]), p["YE-16"]["earned_ded_cap"]) == 12_250_000
    assert min(bracket(900_000_000, p["YE-16"]["earned_ded_brackets"]), p["YE-16"]["earned_ded_cap"]) == p["YE-16"]["earned_ded_cap"]
    assert bracket(60_000_000, p["YE-18"]["tax_rate_brackets"]) == 8_640_000
    assert bracket(14_000_000, p["YE-18"]["tax_rate_brackets"]) == 840_000
    assert bracket(80_000_000, p["YE-19"]["earned_credit_limits"]) == 500_000
    assert bracket(30_000_000, p["YE-19"]["earned_credit_limits"]) == 740_000


def test_correct_row_has_no_findings(conn):
    deps = [SELF]
    fs = _eval(conn, {"dependents": deps, "results": [_legal_row(conn, 55_000_000, deps)]})
    assert [f for f in fs if f["sheet_key"] == "results"] == []


def test_dependent_fix_flows_to_settlement(conn):
    """부모를 기본공제에서 빼면(기본공제 N) 인적공제 → 소득공제합계 → 과세표준 → 산출세액 → 근로소득세액공제
    → 세액공제합계 → 결정세액 → 차감징수세액이 한 번의 검수로 모두 다시 계산된다."""
    parent = {"emp_no": "T001", "relation": "1", "rrn": "500101-1000002", "income": 3_000_000, "basic": "Y"}
    row = _legal_row(conn, 60_000_000, [SELF, parent])
    before = _eval(conn, {"dependents": [SELF, parent], "results": [row]})
    assert any(f["rule_id"] == "YE-01" for f in before)
    assert not [f for f in before if f["sheet_key"] == "results"]           # 파일 안에서는 일관됨

    fixed = dict(parent, basic="N")                                           # YE-01 수정 반영
    after = _eval(conn, {"dependents": [SELF, fixed], "results": [row]})
    res = {f["column_key"]: f for f in after if f["sheet_key"] == "results"}
    assert res["personal_total"]["rule_id"] == "YE-17"
    assert res["personal_total"]["suggested"] == row["personal_total"] - 1_500_000
    expect = _legal_row(conn, 60_000_000, [SELF])
    for col in ("income_ded_total", "tax_base", "calc_tax", "decided_tax", "settle_tax"):
        want = expect["decided_tax"] - row["prepaid_tax"] if col == "settle_tax" else expect[col]
        assert res[col]["suggested"] == want, col
        assert res[col]["vars"].get("chained") == 1
        assert res[col]["is_sample"]                       # 샘플 기준에서 이어진 값 → 자동 수정 대상 아님
    assert res["settle_tax"]["impact"] > 0


def test_own_total_error_does_not_cascade(conn):
    """합계 칸 자체만 틀린 경우(YE-11)는 그 칸만 지적하고 결정세액은 파일 값으로 본다(기존 동작 유지)."""
    deps = [SELF]
    row = _legal_row(conn, 55_000_000, deps)
    row["credit_total"] += 10_000
    row["decided_tax"] -= 10_000
    row["settle_tax"] = row["decided_tax"] - row["prepaid_tax"]
    fs = [f for f in _eval(conn, {"dependents": deps, "results": [row]}) if f["sheet_key"] == "results"]
    assert [(f["rule_id"], f["column_key"]) for f in fs] == [("YE-11", "credit_total")]
    assert fs[0]["is_sample"] is False


def test_child_credit_and_old_template(conn):
    kids = [{"emp_no": "T001", "relation": "4", "rrn": f"{y:02d}0101-3000005", "income": 0, "basic": "Y"} for y in (12, 14, 16)]
    deps = [SELF] + kids
    fs = _eval(conn, {"dependents": deps, "results": [{"emp_no": "T001", "gross": 50_000_000, "child_credit": 0}]})
    f = next(f for f in fs if f["rule_id"] == "YE-20")
    p = _snapshot(conn)[0]["YE-20"]
    assert f["suggested"] == p["child_credit_amounts"]["2"] + p["child_credit_extra"]
    # 2024 귀속은 연도별 기준값을 쓴다
    fs24 = _eval(conn, {"employees": [dict(EMP, tax_year=2024)], "dependents": deps,
                        "results": [{"emp_no": "T001", "gross": 50_000_000, "child_credit": 0}]}, tax_year=2024)
    p24 = _snapshot(conn, 2024)[0]["YE-20"]
    assert next(f for f in fs24 if f["rule_id"] == "YE-20")["suggested"] == p24["child_credit_amounts"]["2"] + p24["child_credit_extra"]
    # 세액공제 열이 없는 구 양식: YE-19·20은 건너뛰고 세액공제합계는 공제내역만으로 본다
    old = {"emp_no": "T001", "gross": 50_000_000, "credit_total": 0}
    fs = _eval(conn, {"dependents": deps, "results": [old]})
    assert not any(f["rule_id"] in ("YE-19", "YE-20", "YE-11") for f in fs)


def test_work_screen_dependent_edit_updates_results(operator, conn, sample_xlsx):
    """작업 화면: 부양가족 기본공제를 N으로 고치면 같은 직원의 정산결과 카드가 새로 뜬다."""
    p = sample_xlsx["연말정산_C001_2026.xlsx"]
    req = conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code='C001' LIMIT 1").fetchone()[0]
    r = operator.post("/work/upload", data={"_csrf": operator.tok, "request_no": req, "tax_year": "2026",
                                            "file": (io.BytesIO(p.read_bytes()), p.name)}, content_type="multipart/form-data")
    doc_id = int(re.search(r"/work/(\d+)$", r.headers["Location"]).group(1))
    st = operator.get(f"/api/docs/{doc_id}/state").get_json()
    target = next(f for f in st["findings"] if f["rule_id"] == "YE-01")
    emp_row = target["row"]
    before = {f["key"] for f in st["findings"] if f["rule_id"] == "YE-17"}
    res = operator.post(f"/api/docs/{doc_id}/edits", json={"edits": [{"sheet_key": "dependents", "row": emp_row,
                                                                          "col_key": "basic", "value": "N"}]},
                        headers={"X-CSRF-Token": operator.tok}).get_json()
    assert res["ok"]
    new = [f for f in res["state"]["findings"] if f["rule_id"] == "YE-17" and f["key"] not in before]
    assert len(new) == 1 and new[0]["sheet_key"] == "results"
    chained = [f for f in res["state"]["findings"] if f["sheet_key"] == "results" and f["row"] == new[0]["row"]]
    assert {f["rule_id"] for f in chained} >= {"YE-17", "YE-11", "YE-12", "YE-18"}


def test_new_rule_counts_as_changed_for_reinspection(conn):
    """기존 DB에 새 룰을 더하는 버전: 활성화 시 '변경 룰'로 잡혀야 영향 문서 재검수·ESRM 기록에 반영된다."""
    active = versions.active_version(conn, 2026)
    rows = [p for p in versions.param_rows(conn, active["id"]) if p["rule_id"] != "YE-20"]
    changes = [{"rule_id": p["rule_id"], "param_key": p["param_key"], "value": __import__("json").loads(p["value"])} for p in rows]
    old_id, _ = versions.create_version(conn, 2026, "manual", None, changes)
    params = versions.load_snapshot(conn, active["id"])[0]["YE-20"]
    new_id, changed = versions.create_version(conn, 2026, "manual", old_id,
                                              [{"rule_id": "YE-20", "param_key": k, "value": v} for k, v in params.items()])
    assert changed == ["YE-20"]
    assert versions.changed_rules_between(conn, old_id, new_id) == ["YE-20"]


def test_demo_amendment_flow_and_reset(admin, conn):
    """시연용 가상 개정: 수집 → 귀속연도 확인 → 변경안 → 회귀 차단 → 의도된 변경 표시 → 반영 → 초기화 → 다시 수집."""
    import json
    from scripts.reset_demo_amendment import reset

    def run_once():
        admin.post("/amendments/collect", data={"_csrf": admin.tok})
        it = conn.execute("SELECT id, stage, hold_reason FROM amendment_items WHERE item_key='SAMPLE-2215000'").fetchone()
        assert it and it["stage"] == "passed" and "귀속연도" in it["hold_reason"]
        admin.post(f"/amendments/{it['id']}/tax-year", data={"_csrf": admin.tok, "tax_year": "2026"})
        p = conn.execute("SELECT id, diff FROM rule_change_proposals WHERE item_id=?", (it["id"],)).fetchone()
        diff = json.loads(p["diff"])
        form = {"_csrf": admin.tok, "action": "approve"}
        for i, d in enumerate(diff):
            form[f"proposed_{i}"] = json.dumps(d["proposed"]) if d["proposed"] is not None else ""
            form[f"source_ref_{i}"] = d["source_ref"]
            if d["include"]:
                form[f"include_{i}"] = form[f"checked_{i}"] = "1"
        admin.post(f"/proposals/{p['id']}/save", data=form)
        assert conn.execute("SELECT status FROM rule_change_proposals WHERE id=?", (p["id"],)).fetchone()[0] == "blocked"
        run = conn.execute("SELECT failures FROM regression_runs WHERE proposal_id=? ORDER BY id DESC", (p["id"],)).fetchone()
        form["expected"] = [f["key"] for f in json.loads(run["failures"]) if not f["accepted"]]
        admin.post(f"/proposals/{p['id']}/save", data=form)
        assert conn.execute("SELECT status FROM rule_change_proposals WHERE id=?", (p["id"],)).fetchone()[0] == "applied"
        return versions.load_snapshot(conn, versions.active_version(conn, 2026)["id"])[0]["YE-20"]["child_credit_amounts"]

    before = versions.load_snapshot(conn, versions.active_version(conn, 2026)["id"])[0]["YE-20"]["child_credit_amounts"]
    assert run_once() == {"1": 300000, "2": 650000}
    assert reset(conn)
    conn.commit()
    assert versions.load_snapshot(conn, versions.active_version(conn, 2026)["id"])[0]["YE-20"]["child_credit_amounts"] == before
    assert run_once() == {"1": 300000, "2": 650000}       # 초기화 후 같은 시연을 다시 할 수 있다


def test_proposal_cannot_be_processed_twice(admin, conn):
    """더블 클릭·재전송으로 같은 변경안이 두 번 처리되지 않는다."""
    import pytest
    from app.services.ruleset import proposals
    admin.post("/amendments/collect", data={"_csrf": admin.tok})
    it = conn.execute("SELECT id FROM amendment_items WHERE item_key='SAMPLE-2215000'").fetchone()
    admin.post(f"/amendments/{it['id']}/tax-year", data={"_csrf": admin.tok, "tax_year": "2026"})
    pid = conn.execute("SELECT id FROM rule_change_proposals WHERE item_id=?", (it["id"],)).fetchone()[0]
    conn.execute("UPDATE rule_change_proposals SET status='applied' WHERE id=?", (pid,))
    with pytest.raises(proposals.ProposalError):
        proposals.update(conn, pid, [], [], "관리자")
    with pytest.raises(proposals.ProposalError):
        proposals.approve(conn, pid, "관리자")
