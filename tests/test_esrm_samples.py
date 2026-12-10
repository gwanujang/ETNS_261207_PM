"""samples/ESRM요청별: 파일 이름의 요청을 고르고 그 파일을 올리면 그대로 받아진다(고객사·귀속연도 일치)."""
import io
import re

from config.settings import SAMPLE_XLSX_DIR

DIR = SAMPLE_XLSX_DIR / "ESRM요청별"


def _post(client, req, path):
    return client.post("/work/upload", data={"_csrf": client.tok, "request_no": req, "file": (io.BytesIO(path.read_bytes()), path.name)},
                       content_type="multipart/form-data")


def test_every_request_file_uploads_to_its_request(admin, conn):
    files = sorted(DIR.glob("SR-*.xlsx"))
    assert len(files) == 8
    # 재검수(104)는 검수(103) 문서의 다음 회차 → 검수 파일을 먼저
    files.sort(key=lambda p: p.name.startswith("SR-2026-000104"))
    for p in files:
        req = p.name.split("_", 1)[0]
        r = _post(admin, req, p)
        assert r.status_code == 302, (p.name, r.data.decode()[:300])
        m = re.search(r"/work/(\d+)$", r.headers["Location"])
        assert m, (p.name, r.headers["Location"])
        d = conn.execute("SELECT client_code, tax_year FROM documents WHERE id=?", (int(m.group(1)),)).fetchone()
        rq = conn.execute("SELECT client_code, tax_year FROM esrm_mock_requests WHERE request_no=?", (req,)).fetchone()
        assert (d["client_code"], d["tax_year"]) == (rq["client_code"], rq["tax_year"]), p.name
