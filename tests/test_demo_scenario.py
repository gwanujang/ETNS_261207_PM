"""v2.2 P6: 지시서 12장 최종 시연 시나리오 15단계를 화면·API 경유로 한 흐름으로 따라간다(전부 가상 데이터).

1 개정 감지 → 2 전후 기준·귀속연도 → 3 검증·승인 → 4 영향 문서 재검수 대상 → 5 담당자 검수 → 6 처리 주체 분류
→ 7 변경값·세액 변화 확인 → 8 수정 후 자동 재검수 → 9 임직원 보완 요청 → 10 고객사 확인 요청 → 11 회신 등록
→ 12 재검수로 해결 확인 → 13 해결 건수·해결률 갱신 → 14 열람·수정 이력 → 15 원본 보존 상태로 수정본 다운로드
"""
import hashlib
import io
import json

from openpyxl import load_workbook

from app.services import impact
from app.services.ruleset import regression
from tests.test_work import _api, _upload

DEMO_KEY = "SAMPLE-2215000"   # 시연용 가상 개정(자녀세액공제 상향)


def _item(conn):
    return dict(conn.execute("SELECT * FROM amendment_items WHERE item_key=?", (DEMO_KEY,)).fetchone())


def _state(c, doc_id):
    return _api(c, f"/api/docs/{doc_id}/state")


def test_fifteen_step_demo_scenario(admin, operator, conn, sample_xlsx):
    # 준비: 담당자가 이번 시즌 문서를 미리 올려 검수해 둔다(기준 변경의 영향 대상)
    doc_id = _upload(operator, conn, sample_xlsx)
    _state(operator, doc_id)

    # 1. 새로운 세법 개정사항이 감지된다
    admin.post("/amendments/collect", data={"_csrf": admin.tok})
    item = _item(conn)
    assert "자녀" in (item["title"] or "")
    assert DEMO_KEY in operator.get("/news").data.decode() or item["title"] in operator.get("/news").data.decode()
    assert impact.system_status(conn, item)["key"] == "waiting"

    # 2. 개정 전후 기준과 적용 귀속연도가 표시된다(관리자가 부칙 적용례로 귀속연도 확인 → 확정 → 변경안 자동 생성)
    admin.post(f"/amendments/{item['id']}/tax-year", data={"_csrf": admin.tok, "tax_year": "2026"})
    item = _item(conn)
    assert item["stage"] == "confirmed" and item["tax_year"] == 2026
    html = admin.get(f"/amendments/{item['id']}").data.decode()
    assert "변경 전" in html and "변경 후" in html and "적용 귀속연도" in html and "2026" in html
    a = impact.for_item(conn, item, dict(conn.execute("SELECT * FROM users WHERE username='admin'").fetchone()))
    assert a["mode"] == "proposed" and a["params"] and a["params"][0]["before"] != a["params"][0]["after"]

    # 3. 변경된 기준이 검증 및 승인된다(제안 값 확인 체크 → 승인 → 회귀 테스트, 의도된 변경 표시)
    p = conn.execute("SELECT * FROM rule_change_proposals WHERE item_id=?", (item["id"],)).fetchone()
    form = {"_csrf": admin.tok, "action": "approve",
            "expected": [c["case_key"] for c in regression.cases_for(conn, 2026)]}   # 회귀 차이는 의도된 변경으로 표시
    for i, d in enumerate(json.loads(p["diff"])):
        form.update({f"proposed_{i}": json.dumps(d["proposed"], ensure_ascii=False), f"include_{i}": "1" if d["include"] else "",
                     f"checked_{i}": "1", f"source_ref_{i}": d["source_ref"] or "조세특례제한법(가상)",
                     f"source_url_{i}": ""})
    r = admin.post(f"/proposals/{p['id']}/save", data=form, follow_redirects=True)
    assert r.status_code == 200 and "기준 반영 완료" in r.data.decode()
    assert impact.system_status(conn, _item(conn))["key"] == "applied"
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='RULESET_ACTIVATE'").fetchone()

    # 4. 해당 기준에 영향을 받는 자료가 재검수 대상으로 표시된다
    rr = conn.execute("SELECT * FROM reinspect_results WHERE document_id=?", (doc_id,)).fetchone()
    assert rr is not None
    a = impact.for_item(conn, _item(conn), dict(conn.execute("SELECT * FROM users WHERE username='operator'").fetchone()))
    assert a["mode"] == "applied" and a["totals"]["documents"] >= 1
    assert "반영 후 실제 재검수 결과" in operator.get(f"/amendments/{item['id']}").data.decode()

    # 5. 담당자가 연말정산 엑셀 자료를 검수한다(작업 화면)
    assert operator.get(f"/work/{doc_id}").status_code == 200
    st = _state(operator, doc_id)
    assert st["findings"] and st["progress"]["inspect_rate"] == 100.0

    # 6. 오류가 담당자 직접 수정 / 임직원 보완 / 고객사 확인 / 관리자 검토 대상으로 분류된다
    owners = {f["issue"]["owner"] for f in st["findings"]}
    assert {"operator", "employee", "client"} <= owners
    calc = next(f for f in st["findings"] if f["issue"]["owner"] == "operator" and not f["auto_ok"])
    r = _api(operator, f"/api/docs/{doc_id}/issues/{calc['issue']['id']}/status",
             {"status": "admin_review", "note": "공제 판단 근거 확인 필요"})
    assert r["ok"] and r["state"]["progress"]["queues"]["admin"] >= 1
    assert all(f["issue"]["verdict"] in ("confirmed", "suspected") for f in st["findings"])

    # 7. 담당자가 직접 수정 가능한 오류의 변경값과 세액 변화를 확인한다(저장하지 않는 미리보기)
    st = r["state"]
    fix = next(f for f in st["findings"] if f["auto_ok"] and f["issue"]["owner"] == "operator")
    pv = _api(operator, f"/api/docs/{doc_id}/preview-fix", {"key": fix["key"]})
    assert pv["ok"] and pv["preview"]["from"] != pv["preview"]["to"] and "impact" in pv["preview"]
    assert fix["key"] in [f["key"] for f in _state(operator, doc_id)["findings"]]    # 아직 저장 안 됨
    resolved_before = _state(operator, doc_id)["progress"]["resolved"]

    # 8. 수정 승인 후 자동 재검수가 실행된다(해결은 재검수에서 오류가 사라졌을 때만)
    r = _api(operator, f"/api/docs/{doc_id}/fix", {"key": fix["key"]})
    assert r["ok"] and r["changes"]
    assert conn.execute("SELECT status FROM issues WHERE id=?", (fix["issue"]["id"],)).fetchone()[0] == "resolved"

    # 9. 서류 보완이 필요한 직원에게 요청문을 생성한다(같은 직원 항목 묶음, 개인정보 제거)
    st = r["state"]
    emp = next(f for f in st["findings"] if f["issue"]["owner"] == "employee" and f["rule_id"] == "YE-02")
    d = _api(operator, f"/api/docs/{doc_id}/issues/{emp['issue']['id']}/request-draft")
    assert d["ok"] and d["target"] == "employee" and "필요 자료" in d["body"]
    r = _api(operator, f"/api/docs/{doc_id}/requests", {"issue_ids": [x["id"] for x in d["issues"]], "body": d["body"],
                                                        "due_date": "2026-12-20", "channel": "manual"})
    assert r["ok"]
    emp_rid = next(q["id"] for q in r["state"]["requests"] if q["request_no"] == r["request_no"])

    # 10. 고객사 담당자의 확인이 필요한 항목도 별도로 요청한다
    cli = next(f for f in r["state"]["findings"] if f["issue"]["owner"] == "client" and f["issue"]["status"] == "open")
    d2 = _api(operator, f"/api/docs/{doc_id}/issues/{cli['issue']['id']}/request-draft")
    assert d2["ok"] and d2["target"] == "client"
    r = _api(operator, f"/api/docs/{doc_id}/requests", {"issue_ids": [x["id"] for x in d2["issues"]], "body": d2["body"],
                                                        "due_date": "2026-12-20", "channel": "esrm_mock"})
    assert r["ok"] and r["request_no"] != d["issues"][0].get("request_no")
    assert r["state"]["progress"]["queues"]["employee_wait"] >= 1 and r["state"]["progress"]["queues"]["client_wait"] >= 1

    # 11. 회신 및 보완 자료를 등록한다(회신만으로는 해결 아님)
    r = _api(operator, f"/api/docs/{doc_id}/requests/{emp_rid}/reply", {"text": "부양가족 총급여 0원(퇴사) 확인 자료 회신"})
    assert r["ok"]
    assert conn.execute("SELECT status FROM issues WHERE id=?", (emp["issue"]["id"],)).fetchone()[0] == "replied"

    # 12. 재검수를 통해 해결 여부를 확인한다(회신 내용대로 값을 고침 → 재검수에서 사라짐)
    r = _api(operator, f"/api/docs/{doc_id}/edits",
             {"edits": [{"sheet_key": "dependents", "row": emp["row"], "col_key": "wage", "value": "0"}]})
    assert r["ok"]
    assert conn.execute("SELECT status FROM issues WHERE id=?", (emp["issue"]["id"],)).fetchone()[0] == "resolved"
    assert conn.execute("SELECT status FROM requests WHERE id=?", (emp_rid,)).fetchone()[0] == "closed"

    # 13. 해결 완료 건수와 전체 해결률이 갱신된다
    pg = r["state"]["progress"]
    assert pg["resolved"] >= resolved_before + 2 and pg["resolve_rate"] > 0
    assert "해결 " in operator.get("/documents").data.decode()

    # 14. 누가 자료를 열람하고 수정했는지 확인한다(관리자 감사 로그, 이슈 이력)
    logs = admin.get("/audit").data.decode()
    assert "DOCUMENT_VIEW" in logs and "FIX_APPROVE" in logs and "CELL_EDIT" in logs and "REQUEST_SENT" in logs
    tl = _api(operator, f"/api/docs/{doc_id}/issues/{emp['issue']['id']}/timeline")
    kinds = [e["kind"] for e in tl["events"]]
    assert {"detected", "request", "reply", "resolved"} <= set(kinds)
    assert conn.execute("SELECT COUNT(*) FROM change_log WHERE document_id=? AND actor='담당자'", (doc_id,)).fetchone()[0] >= 2

    # 15. 원본을 보존한 상태에서 수정 결과를 다운로드한다
    src = sample_xlsx["연말정산_C001_2026.xlsx"].read_bytes()
    orig = operator.get(f"/inspections/documents/{doc_id}/original")
    assert orig.status_code == 200 and hashlib.sha256(orig.data).hexdigest() == hashlib.sha256(src).hexdigest()
    dl = operator.get(f"/work/{doc_id}/download")
    assert dl.status_code == 200 and dl.data != src
    wb = load_workbook(io.BytesIO(dl.data))
    assert any("변경" in n for n in wb.sheetnames)       # 수정본에는 변경 이력 시트가 붙는다
