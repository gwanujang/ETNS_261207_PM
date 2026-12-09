"""v2.2 P4: 고객사별 접근 권한, 사용자 관리, 열람 기록, 동시 수정 충돌, 마스킹."""
import io

import pytest

from tests.conftest import login
from tests.test_work import _api, _upload


@pytest.fixture()
def operator2(app):
    """시드: 담당자2는 C003·C004만 배정(샘플 문서는 C001)."""
    c = app.test_client()
    c.tok = login(c, "operator2", "1234")
    return c


def _uid(conn, username):
    return conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()[0]


def test_unassigned_client_documents_are_invisible(operator, operator2, admin, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _api(operator, f"/api/docs/{doc_id}/state")
    iid = st["findings"][0]["issue"]["id"]
    run = conn.execute("SELECT run_code FROM inspection_runs WHERE document_id=?", (doc_id,)).fetchone()[0]
    for url in (f"/work/{doc_id}", f"/api/docs/{doc_id}/state", f"/inspections/documents/{doc_id}/original",
                f"/inspections/{run}/report.xlsx", f"/api/docs/{doc_id}/issues/{iid}/timeline"):
        assert operator2.get(url).status_code == 404, url
    r = operator2.post(f"/api/docs/{doc_id}/skip", json={"key": st["findings"][0]["key"]}, headers={"X-CSRF-Token": operator2.tok})
    assert r.status_code == 404
    assert conn.execute("SELECT COUNT(*) FROM audit_logs WHERE action='ACCESS_DENIED' AND target_id=?",
                        (str(doc_id),)).fetchone()[0] >= 6
    # 목록·집계에서도 빠짐
    name = "연말정산_C001_2026.xlsx"
    assert name not in operator2.get("/documents").data.decode()
    assert name not in operator2.get("/work").data.decode()
    assert name not in operator2.get("/issues").data.decode()
    assert "SR-2026-000101" not in operator2.get("/work").data.decode()       # 업로드할 요청 목록에도 없음
    assert name in operator.get("/documents").data.decode()
    assert name in admin.get("/documents").data.decode()
    # 배정되지 않은 고객사 요청으로는 올릴 수 없음
    with pytest.raises(AssertionError):
        _upload(operator2, conn, sample_xlsx)


def test_admin_assigns_client_and_access_follows(operator, operator2, admin, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    uid = _uid(conn, "operator2")
    html = admin.get("/users").data.decode()
    assert "사용자·고객사 배정" in html and "담당자2" in html
    r = admin.post(f"/users/{uid}", data={"_csrf": admin.tok, "act": "save", "role": "operator",
                                          "clients": ["C001", "C004"]})
    assert r.status_code == 302
    assert operator2.get(f"/work/{doc_id}").status_code == 200
    a = conn.execute("SELECT detail FROM audit_logs WHERE action='ACCESS_CHANGE' ORDER BY id DESC").fetchone()[0]
    assert "C001" in a and "C003" in a     # 추가 C001, 제거 C003
    assert operator.get("/users").status_code == 403


def test_user_create_disable_and_guards(admin, conn, app):
    r = admin.post("/users/new", data={"_csrf": admin.tok, "username": "kim", "display_name": "김담당",
                                       "role": "operator", "clients": ["C002"]})
    assert r.status_code == 302
    flashed = admin.get("/users").data.decode()
    assert "임시 비밀번호" in flashed
    u = conn.execute("SELECT * FROM users WHERE username='kim'").fetchone()
    assert u["must_change_pw"] == 1
    assert conn.execute("SELECT client_code FROM user_clients WHERE user_id=?", (u["id"],)).fetchone()[0] == "C002"
    admin.post(f"/users/{u['id']}", data={"_csrf": admin.tok, "act": "disable"})
    assert conn.execute("SELECT disabled_at FROM users WHERE id=?", (u["id"],)).fetchone()[0]
    # 자기 자신 사용 중지·권한 낮추기는 막힘
    me = _uid(conn, "admin")
    admin.post(f"/users/{me}", data={"_csrf": admin.tok, "act": "disable"})
    admin.post(f"/users/{me}", data={"_csrf": admin.tok, "act": "save", "role": "operator"})
    row = conn.execute("SELECT role, disabled_at FROM users WHERE id=?", (me,)).fetchone()
    assert row["role"] == "admin" and row["disabled_at"] is None
    assert admin.post("/users/new", data={"_csrf": admin.tok, "username": "kim", "display_name": "중복"}).status_code == 302
    assert conn.execute("SELECT COUNT(*) FROM users WHERE username='kim'").fetchone()[0] == 1


def test_disabled_user_cannot_log_in(admin, operator, conn, app):
    uid = _uid(conn, "operator")
    admin.post(f"/users/{uid}", data={"_csrf": admin.tok, "act": "disable"})
    assert operator.get("/work").status_code == 302           # 기존 세션도 끊김
    c = app.test_client()
    with pytest.raises(AssertionError):
        login(c, "operator", "1234")


def test_view_is_logged(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    operator.get(f"/work/{doc_id}")
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='DOCUMENT_VIEW' AND target_id=?", (str(doc_id),)).fetchone()


def test_stale_revision_is_rejected(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    st = _api(operator, f"/api/docs/{doc_id}/state")
    base = str(st["document"]["revision"])
    f = next(x for x in st["findings"] if x["auto_ok"])
    h = {"X-CSRF-Token": operator.tok, "X-Base-Revision": base}
    r = operator.post(f"/api/docs/{doc_id}/fix", json={"key": f["key"]}, headers=h)
    assert r.status_code == 200 and r.get_json()["ok"]
    # 다른 탭(다른 사람)이 옛 수정본 번호로 저장하려 하면 409
    st2 = r.get_json()["state"]
    g = next(x for x in st2["findings"] if x["stage"] == 1)
    r = operator.post(f"/api/docs/{doc_id}/skip", json={"key": g["key"]}, headers=h)
    assert r.status_code == 409 and r.get_json()["conflict"]
    assert conn.execute("SELECT 1 FROM audit_logs WHERE action='EDIT_CONFLICT'").fetchone()
    h["X-Base-Revision"] = str(st2["document"]["revision"])
    assert operator.post(f"/api/docs/{doc_id}/skip", json={"key": g["key"]}, headers=h).status_code == 200


def test_doc_notifications_follow_access(operator, operator2, conn, sample_xlsx):
    from app.services import notify
    doc_id = _upload(operator, conn, sample_xlsx)
    notify.send(conn, "reinspect_diff", "결과가 달라진 문서", link=f"/work/{doc_id}")
    notify.send(conn, "rule_applied", "기준 반영", link="/rules")
    conn.commit()
    u2 = conn.execute("SELECT * FROM users WHERE username='operator2'").fetchone()
    u1 = conn.execute("SELECT * FROM users WHERE username='operator'").fetchone()
    titles2 = [n["title"] for n in notify.list_for(conn, u2)]
    assert "기준 반영" in titles2 and "결과가 달라진 문서" not in titles2
    assert "결과가 달라진 문서" in [n["title"] for n in notify.list_for(conn, u1)]
    assert notify.unread_count(conn, u2) == len(notify.list_for(conn, u2, unread_only=True))


def test_masking():
    from app.services import privacy
    assert privacy.mask_empno("E001") == "E*01" and privacy.mask_empno("E012") == "E*12"
    assert privacy.mask_empno("E123456") == "E****56"
