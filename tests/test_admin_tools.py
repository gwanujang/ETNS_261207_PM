"""관리자 도구: 화면에서 시연 초기화, 할 일 서랍, 문서 삭제(소프트 삭제)·복원, 롤백."""
import io
import re

from app.services import demo, todo
from app.services.ruleset import versions


def _upload(client, conn, sample_xlsx, name="연말정산_C001_2026.xlsx"):
    p = sample_xlsx[name]
    req = conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code='C001' LIMIT 1").fetchone()[0]
    r = client.post("/work/upload", data={"_csrf": client.tok, "request_no": req, "tax_year": "2026",
                                          "file": (io.BytesIO(p.read_bytes()), p.name)}, content_type="multipart/form-data")
    return int(re.search(r"/work/(\d+)$", r.headers["Location"]).group(1))


def _user(conn, name):
    return dict(conn.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone())


def test_demo_reset_from_settings_screen(admin, operator, conn):
    assert demo.amendment_state(conn) == "ready"
    assert "시연 초기화" in admin.get("/settings").get_data(as_text=True)
    admin.post("/amendments/collect", data={"_csrf": admin.tok})
    conn.commit()
    assert demo.amendment_state(conn) == "collected"
    # 담당자는 초기화할 수 없다
    operator.post("/settings/demo-reset", data={"_csrf": operator.tok})
    assert demo.amendment_state(conn) == "collected"
    r = admin.post("/settings/demo-reset", data={"_csrf": admin.tok}, follow_redirects=True)
    assert "시연 초기화 완료" in r.get_data(as_text=True)
    assert demo.amendment_state(conn) == "ready"
    assert conn.execute("SELECT COUNT(*) FROM audit_logs WHERE action='DEMO_AMENDMENT_RESET'").fetchone()[0] == 1
    admin.post("/amendments/collect", data={"_csrf": admin.tok})
    assert demo.amendment_state(conn) == "collected"          # 다시 처음부터 시연 가능


def test_rollback_from_rulesets_accepts_regression_diff(admin, conn):
    """기준 DB 화면 [이 버전으로 롤백]: 예전에 승인한 값으로 돌아가면 회귀 차이가 나도 막히지 않는다."""
    import json
    v1 = versions.active_version(conn, 2026)
    p = versions.load_snapshot(conn, v1["id"])[0]["YE-20"]
    vid, _ = versions.create_version(conn, 2026, "manual", v1["id"],
                                     [{"rule_id": "YE-20", "param_key": "child_credit_amounts",
                                       "value": {k: v + 100000 for k, v in p["child_credit_amounts"].items()}}], approved_by="관리자")
    from app.services.ruleset import apply
    keys = [c["case_key"] for c in __import__("app.services.ruleset.regression", fromlist=["x"]).cases_for(conn, 2026)]
    assert apply.finalize(conn, vid, keys, "관리자", method="manual")["status"] == "applied"
    conn.commit()
    admin.post(f"/rulesets/version/{v1['id']}/rollback", data={"_csrf": admin.tok})
    now = versions.active_version(conn, 2026)
    assert now["origin"] == "rollback"
    assert versions.load_snapshot(conn, now["id"])[0]["YE-20"]["child_credit_amounts"] == p["child_credit_amounts"]
    assert conn.execute("SELECT COUNT(*) FROM audit_logs WHERE action='ROLLBACK_ACCEPT_DIFF'").fetchone()[0] == 1


def test_todo_drawer_lists_urgent_and_continue(admin, operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    operator.get(f"/work/{doc_id}")           # 작업 요약(남은 항목) 생성
    admin.post("/amendments/collect", data={"_csrf": admin.tok})
    conn.commit()
    t = todo.build(conn, _user(conn, "operator"))
    assert any(x["link"].split("?")[0] == f"/work/{doc_id}" for x in t["next"])   # 담당자: 첫 화면 '이어서 검수'와 같은 링크
    html = operator.get("/work").get_data(as_text=True)
    assert "todo-drawer" in html and "1. 미처리 오류:" in html      # 첫 화면과 같은 우선순위 목록
    t = todo.build(conn, _user(conn, "admin"))
    links = [x["link"] for x in t["next"]]
    assert any(l.startswith("/amendments/") for l in links)    # 관리자: 귀속연도 확인 대기(기준 변경)
    from app.services import settings_service
    settings_service.set_value(conn, "approval_required", True)      # 내부 결재 중이면 운영 권한자에게 결재 대기
    conn.commit()
    from tests.test_demo_scenario import _api, _state
    f = next(x for x in _state(operator, doc_id)["findings"] if x.get("issue"))
    assert _api(operator, f"/api/docs/{doc_id}/issues/{f['issue']['id']}/status", {"status": "admin_review", "note": "판단 필요"})["ok"]
    assert any("예외 승인 요청" in x["title"] for x in todo.build(conn, _user(conn, "admin"))["next"])   # 결정할 일
    # 긴급 알림은 누르면 확인 처리되어 빠진다
    conn.execute("INSERT INTO notifications(kind, title, body, link, target_role, created_at) "
                 "VALUES ('reinspect_diff','검수 결과 달라짐','b','/documents','all','2026-12-07 10:00:00')")
    conn.commit()
    urgent = todo.build(conn, _user(conn, "admin"))["urgent"]
    n = next(x for x in urgent if x["title"] == "검수 결과 달라짐")
    admin.post("/notifications/read", data={"_csrf": admin.tok, "id": n["nid"], "next": n["link"]})
    assert not any(x["title"] == "검수 결과 달라짐" for x in todo.build(conn, _user(conn, "admin"))["urgent"])


def test_admin_soft_delete_and_restore(admin, operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    name = conn.execute("SELECT original_name FROM documents WHERE id=?", (doc_id,)).fetchone()[0]
    # 담당자는 삭제 불가
    operator.post(f"/documents/{doc_id}/delete", data={"_csrf": operator.tok})
    assert conn.execute("SELECT deleted_at FROM documents WHERE id=?", (doc_id,)).fetchone()[0] is None
    admin.post(f"/documents/{doc_id}/delete", data={"_csrf": admin.tok})
    assert conn.execute("SELECT deleted_by FROM documents WHERE id=?", (doc_id,)).fetchone()[0]
    admin.get("/documents")                                                # 삭제 안내 메시지 소비
    assert name not in admin.get("/documents").get_data(as_text=True)
    assert name not in admin.get("/work").get_data(as_text=True)
    assert name in admin.get("/documents?deleted=1").get_data(as_text=True)
    assert admin.get(f"/work/{doc_id}").status_code == 302                 # 삭제된 문서는 작업 화면이 열리지 않음
    from app.services import reinspect
    assert all(d["id"] != doc_id for d, _ in reinspect.affected_documents(conn, 2026, ["YE-20"]))
    from app.services.inspection import engine
    assert all(o["document_id"] != doc_id for v in engine.other_dependents(conn, "C001", 2026, -1).values() for o in v)
    # 기록은 남는다
    assert conn.execute("SELECT COUNT(*) FROM inspection_runs WHERE document_id=?", (doc_id,)).fetchone()[0] >= 1
    assert conn.execute("SELECT COUNT(*) FROM audit_logs WHERE action='DOCUMENT_DELETE'").fetchone()[0] == 1
    admin.post(f"/documents/{doc_id}/restore", data={"_csrf": admin.tok})
    assert name in admin.get("/documents").get_data(as_text=True)
    assert admin.get(f"/work/{doc_id}").status_code == 200


def test_added_columns_migrate_old_db(tmp_path):
    """예전 스키마 DB에도 새 칼럼이 한 번만 더해진다."""
    import sqlite3
    from app.db import connect, init_schema
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE documents (id INTEGER PRIMARY KEY, esrm_request_no TEXT NOT NULL, client_code TEXT NOT NULL, "
              "tax_year INTEGER NOT NULL, original_name TEXT NOT NULL, stored_path TEXT NOT NULL, sha256 TEXT NOT NULL, "
              "uploaded_by TEXT, uploaded_at TEXT NOT NULL)")
    c.commit(); c.close()
    conn = connect(db)
    init_schema(conn); init_schema(conn)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(documents)")]
    assert "deleted_at" in cols and "deleted_by" in cols
    conn.close()
