"""문서 업로드: 검증 → 저장(서버 생성 경로) → 양식 확인 → ESRM '검수 요청' 기록."""
import hashlib
import shutil
from pathlib import Path

from app.db import now_str, one
from app.services import audit, esrm_service
from app.services.inspection.document import TemplateError, parse_workbook
from app.db import register_file
from config.settings import MAX_UPLOAD_BYTES, STORAGE_DIR, to_rel


class UploadError(Exception):
    pass


def find_same_file(conn, request_no, tax_year, data: bytes):
    """같은 ESRM 요청·귀속연도에 내용까지 똑같은 파일(sha256)이 이미 올라와 있으면 그 문서(삭제된 것 제외, 가장 최근).
    같은 파일을 다시 올려 작업본이 중복으로 생기지 않게 화면 업로드에서 쓴다. 내용이 다르면 None(새 문서로 받음)."""
    try:
        ty = int(tax_year)
    except (TypeError, ValueError):
        return None
    return one(conn, "SELECT * FROM documents WHERE esrm_request_no=? AND tax_year=? AND sha256=? AND deleted_at IS NULL "
                     "ORDER BY id DESC LIMIT 1", (request_no, ty, hashlib.sha256(data).hexdigest()))


def save_upload(conn, filename, data: bytes, request_no, tax_year, actor):
    if not filename or Path(filename).suffix.lower() != ".xlsx":
        raise UploadError("xlsx 파일만 올릴 수 있습니다")
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadError(f"파일이 너무 큽니다(최대 {MAX_UPLOAD_BYTES // 1024 // 1024}MB)")
    if not data.startswith(b"PK"):
        raise UploadError("엑셀(xlsx) 형식이 아닙니다")
    req = esrm_service.adapter(conn).get_request(conn, request_no)
    if req is None:
        raise UploadError("ESRM 요청 번호를 찾을 수 없습니다")
    original_name = Path(filename.replace("\\", "/")).name[:120]
    sha = hashlib.sha256(data).hexdigest()
    cur = conn.execute(
        "INSERT INTO documents(esrm_request_no, client_code, tax_year, original_name, stored_path, sha256, uploaded_by, uploaded_at) "
        "VALUES (?,?,?,?,?,?,?,?)", (request_no, req["client_code"], int(tax_year), original_name, "", sha, actor, now_str()))
    doc_id = cur.lastrowid
    folder = STORAGE_DIR / f"doc_{doc_id:06d}" / "original"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "original.xlsx"
    path.write_bytes(data)
    try:
        parse_workbook(path, int(tax_year))
    except TemplateError:
        shutil.rmtree(folder.parent, ignore_errors=True)
        raise
    except Exception as e:
        shutil.rmtree(folder.parent, ignore_errors=True)
        raise UploadError(f"엑셀 파일을 읽을 수 없습니다: {e}") from None
    conn.execute("UPDATE documents SET stored_path=? WHERE id=?", (to_rel(path), doc_id))
    register_file(path)
    audit.log(conn, actor, "FILE_UPLOAD", "document", doc_id, {"request_no": request_no, "tax_year": int(tax_year), "sha256": sha[:12]})
    esrm_service.record(conn, request_no, "INSPECTION_REQUESTED",
                        {"document_ref": doc_id, "file_hash12": sha[:12], "tax_year": int(tax_year), "approver": actor},
                        client_code=req["client_code"])
    return one(conn, "SELECT * FROM documents WHERE id=?", (doc_id,))


def file_sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
