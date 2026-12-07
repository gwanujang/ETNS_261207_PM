import io
import re

PAGES = ["/", "/guide", "/work", "/documents", "/documents?q=SR&tax_year=2026", "/news", "/notifications", "/amendments/", "/proposals/", "/rules", "/rules/YE-01", "/rules?sample=1&tax_year=2025", "/rulesets/2026", 
         "/inspections/", "/esrm/",
         "/esrm/history.csv", "/settings", "/audit", "/audit.csv", "/regression"]


def test_all_pages_render_for_admin(admin):
    for p in PAGES:
        r = admin.get(p, follow_redirects=True)
        assert r.status_code == 200, (p, r.data.decode()[:2000])


def test_end_to_end_upload_fix_revert(admin, sample_xlsx, conn):
    path = sample_xlsx["연말정산_C001_2026.xlsx"]
    req = conn.execute("SELECT request_no FROM esrm_mock_requests WHERE client_code='C001' LIMIT 1").fetchone()[0]
    r = admin.post("/inspections/upload", data={"_csrf": admin.tok, "request_no": req, "tax_year": "2026",
                                                "file": (io.BytesIO(path.read_bytes()), path.name)},
                   content_type="multipart/form-data")
    assert r.status_code == 302, r.data.decode()[:1000]
    loc = r.headers["Location"]
    page = admin.get(loc)
    assert page.status_code == 200, page.data.decode()[:3000]
    assert "/work/" in loc
    run_code = conn.execute("SELECT run_code FROM inspection_runs ORDER BY id DESC LIMIT 1").fetchone()[0]
    fid = conn.execute("SELECT f.id FROM findings f JOIN inspection_runs r ON r.id=f.run_id WHERE r.run_code=? "
                       "AND f.suggested_value IS NOT NULL ORDER BY f.id LIMIT 1", (run_code,)).fetchone()[0]
    r = admin.post(f"/inspections/{run_code}/decide", data={"_csrf": admin.tok, "action": "approve", "id": fid})
    assert r.status_code == 302
    ch = conn.execute("SELECT id FROM change_log ORDER BY id DESC LIMIT 1").fetchone()
    assert ch is not None
    r = admin.post(f"/inspections/changes/{ch[0]}/revert", data={"_csrf": admin.tok, "next": loc})
    assert r.status_code == 302
    assert admin.get(loc).status_code == 200
    assert admin.get(f"/inspections/{run_code}/report.xlsx").status_code == 200
    rev = conn.execute("SELECT id FROM revisions ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert admin.get(f"/inspections/revisions/{rev}").status_code == 200
    assert admin.get("/esrm/", follow_redirects=True).status_code == 200


REPLAY = ["/replay/", "/replay/events?from=2024-01-01&to=2027-12-31", "/replay/as-of?date=2026-12-31"]


def test_replay_only_in_presentation_mode(admin, conn):
    assert admin.get("/replay/").status_code == 302
    assert admin.get("/replay/as-of?date=2026-12-31").status_code == 403
    assert url_for_replay() not in admin.get("/work").data.decode()
    from app.services import settings_service
    settings_service.set_value(conn, "presentation_mode", True, "test")
    conn.commit()
    for p in REPLAY:
        r = admin.get(p)
        assert r.status_code == 200, (p, r.data.decode()[:500])
    assert url_for_replay() in admin.get("/work").data.decode()


def url_for_replay():
    return 'href="/replay/"'
