"""v2.2 P1: 오류 추적(이슈) — 같은 오류 이어 추적, 재검수로만 해결, 재발 시 재오픈, 처리 주체, 추가만 가능한 이력."""
import pytest

from tests.test_work import _api, _upload


def _state(client, doc_id):
    return _api(client, f"/api/docs/{doc_id}/state")


def _issue_rows(conn, doc_id):
    return {r["id"]: dict(r) for r in conn.execute("SELECT * FROM issues WHERE document_id=?", (doc_id,))}


def test_every_finding_becomes_one_issue(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)
    assert st["findings"] and all(f.get("issue") for f in st["findings"])
    for f in st["findings"]:
        i = f["issue"]
        assert i["status"] == "open" and i["verdict"] in ("confirmed", "suspected")
        assert i["owner_label"] and i["status_label"] == "미처리"
    # 처리 주체 기본값: 공제 요건은 임직원, 정산결과 산식은 담당자
    ye02 = next(f for f in st["findings"] if f["rule_id"] == "YE-02")
    assert ye02["issue"]["owner"] == "employee"
    calc = next(f for f in st["findings"] if f["sheet_key"] == "results" and f["rule_id"] in ("YE-11", "YE-12", "YE-16", "YE-18"))
    assert calc["issue"]["owner"] == "operator"
    # 공제 요건·샘플값 기준은 '확정'이 아니라 '의심'
    assert ye02["issue"]["verdict"] == "suspected"
    # 다시 열어도 이슈가 늘지 않는다(중복 집계 없음)
    n = conn.execute("SELECT COUNT(*) FROM issues WHERE document_id=?", (doc_id,)).fetchone()[0]
    _state(operator, doc_id)
    assert conn.execute("SELECT COUNT(*) FROM issues WHERE document_id=?", (doc_id,)).fetchone()[0] == n
    assert st["issues"]["total"] == n and st["issues"]["active"] == n
    assert conn.execute("SELECT COUNT(*) FROM issue_events WHERE kind='detected'").fetchone()[0] == n


def test_fix_resolves_by_recheck_and_revert_reopens(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)
    f = next(x for x in st["findings"] if x["suggested"] is not None and x["sheet_key"] == "results")
    iid = f["issue"]["id"]
    r = _api(operator, f"/api/docs/{doc_id}/fix", {"key": f["key"]})
    assert r["ok"]
    row = _issue_rows(conn, doc_id)[iid]
    assert row["status"] == "resolved" and row["resolved_at"] and row["resolved_by"]
    assert r["state"]["issues"]["by_status"]["resolved"] >= 1
    assert any(x["id"] == iid for x in r["state"]["issues"]["resolved_list"])
    ev = [e["kind"] for e in conn.execute("SELECT kind FROM issue_events WHERE issue_id=? ORDER BY id", (iid,))]
    assert ev[:2] == ["detected", "resolved"]
    # 되돌리면 같은 오류가 다시 나온다 → 같은 이슈가 재오픈, 재발 1회
    change_id = r["changes"][0]
    r = _api(operator, f"/api/docs/{doc_id}/revert", {"change_id": change_id})
    assert r["ok"]
    back = next(x for x in r["state"]["findings"] if x["rule_id"] == f["rule_id"] and x["cell"] == f["cell"])
    assert back["issue"]["id"] == iid
    row = _issue_rows(conn, doc_id)[iid]
    assert row["status"] == "open" and row["reopen_count"] == 1 and row["resolved_at"] is None
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='ISSUE_REOPEN'").fetchone()


def test_value_change_keeps_same_issue(operator, conn, sample_xlsx):
    """현재 값이 바뀌어도(아직 오류면) 같은 이슈로 이어진다."""
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _state(operator, doc_id)
    f = next(x for x in st["findings"] if x["sheet_key"] == "results" and isinstance(x["current"], (int, float))
             and isinstance(x["suggested"], (int, float)) and x["suggested"] != x["current"] + 1)
    r = _api(operator, f"/api/docs/{doc_id}/edits",
             {"edits": [{"sheet_key": "results", "row": f["row"], "col_key": f["column_key"], "value": str(int(f["current"]) + 1)}]})
    assert r["ok"]
    g = next(x for x in r["state"]["findings"] if x["rule_id"] == f["rule_id"] and x["cell"] == f["cell"])
    assert g["key"] != f["key"] and g["issue"]["id"] == f["issue"]["id"] and g["issue"]["status"] == "open"


def test_skip_defers_and_undo_reopens(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    f = _state(operator, doc_id)["findings"][0]
    r = _api(operator, f"/api/docs/{doc_id}/skip", {"key": f["key"]})
    assert next(x for x in r["state"]["findings"] if x["key"] == f["key"])["issue"]["status"] == "deferred"
    r = _api(operator, f"/api/docs/{doc_id}/skip", {"key": f["key"], "undo": True})
    assert next(x for x in r["state"]["findings"] if x["key"] == f["key"])["issue"]["status"] == "open"
    assert r["state"]["issues"]["by_status"]["deferred"] == 0


def test_owner_change_and_manual_transitions(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    f = next(x for x in _state(operator, doc_id)["findings"] if x["rule_id"] == "YE-02")
    iid = f["issue"]["id"]
    r = _api(operator, f"/api/docs/{doc_id}/issues/{iid}/owner", {"owner": "client"})
    assert r["ok"]
    assert next(x for x in r["state"]["findings"] if x["issue"]["id"] == iid)["issue"]["owner"] == "client"
    # 다시 검사해도 직접 바꾼 처리 주체는 유지
    st = _state(operator, doc_id)
    i = next(x for x in st["findings"] if x["issue"]["id"] == iid)["issue"]
    assert i["owner"] == "client" and i["owner_overridden"]
    assert st["issues"]["by_owner"]["client"] >= 1
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='ISSUE_OWNER_CHANGE'").fetchone()
    assert not _api(operator, f"/api/docs/{doc_id}/issues/{iid}/owner", {"owner": "nobody"})["ok"]
    # 사람이 '해결'로 바꿀 수는 없다(재검수가 정함)
    bad = _api(operator, f"/api/docs/{doc_id}/issues/{iid}/status", {"status": "resolved"})
    assert not bad["ok"] and "바꿀 수 없습니다" in bad["error"]
    ok = _api(operator, f"/api/docs/{doc_id}/issues/{iid}/status", {"status": "in_review"})
    assert ok["ok"]
    assert next(x for x in ok["state"]["findings"] if x["issue"]["id"] == iid)["issue"]["status"] == "in_review"
    tl = _api(operator, f"/api/docs/{doc_id}/issues/{iid}/timeline")
    assert [e["kind"] for e in tl["events"]] == ["detected", "owner", "status"]
    assert _api(operator, f"/api/docs/{doc_id}/issues/999999/timeline")["ok"] is False


def test_rule_owner_setting_applies_to_open_issues(admin, operator, conn, sample_xlsx):
    from app.services import settings_service
    doc_id = _upload(operator, conn, sample_xlsx)
    f = next(x for x in _state(operator, doc_id)["findings"] if x["rule_id"] == "YE-02")
    assert f["issue"]["owner"] == "employee"
    settings_service.set_value(conn, "rule_owners", {"YE-02": "admin"})
    conn.commit()
    g = next(x for x in _state(operator, doc_id)["findings"] if x["issue"]["id"] == f["issue"]["id"])
    assert g["issue"]["owner"] == "admin"
    page = admin.get("/settings").data.decode()
    assert "처리 주체 기본값" in page and 'name="owner_YE-02"' in page


def test_issue_events_append_only(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    _state(operator, doc_id)
    with pytest.raises(Exception):
        conn.execute("UPDATE issue_events SET kind='x'")
    with pytest.raises(Exception):
        conn.execute("DELETE FROM issue_events")
