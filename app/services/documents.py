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


def _validate(filename, data):
    if not filename or Path(filename).suffix.lower() != ".xlsx":
        raise UploadError("xlsx 파일만 올릴 수 있습니다")
    if len(data) > MAX_UPLOAD_BYTES:
        raise UploadError(f"파일이 너무 큽니다(최대 {MAX_UPLOAD_BYTES // 1024 // 1024}MB)")
    if not data.startswith(b"PK"):
        raise UploadError("엑셀(xlsx) 형식이 아닙니다")


def document_for_request(conn, request_no, tax_year):
    """ESRM 요청 1건(+귀속연도)의 작업 문서. 요청 하나에는 문서를 하나만 둔다(삭제된 것 제외, 여럿이면 가장 최근)."""
    try:
        ty = int(tax_year)
    except (TypeError, ValueError):
        return None
    return one(conn, "SELECT * FROM documents WHERE esrm_request_no=? AND tax_year=? AND deleted_at IS NULL "
                     "ORDER BY id DESC LIMIT 1", (request_no, ty))


def add_version(conn, document, filename, data: bytes, actor):
    """같은 요청에 엑셀을 다시 올리면 새 문서가 아니라 그 문서의 새 판으로 넣는다.
    원본·이전 판은 그대로 남고, 처리 기록(이슈·요청)은 이어진다. → {"status": "same"|"added", "version": n}"""
    from app.services.fixing import fixer
    _validate(filename, data)
    if document.get("closed_at"):
        raise UploadError("마감된 문서라 새 파일을 받을 수 없습니다. 관리자에게 마감 해제를 요청하세요.")
    cur_path, cur_ver = fixer.current_file(conn, document)
    sha = hashlib.sha256(data).hexdigest()
    if Path(cur_path).exists() and file_sha256(cur_path) == sha:
        return {"status": "same", "version": cur_ver}
    ver = cur_ver + 1
    folder = STORAGE_DIR / f"doc_{document['id']:06d}" / "revised"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{fixer._safe(Path(document['original_name']).stem)}_v{ver}_upload.xlsx"
    path.write_bytes(data)
    try:
        parse_workbook(path, int(document["tax_year"]))
    except TemplateError:
        path.unlink(missing_ok=True)
        raise
    except Exception as e:
        path.unlink(missing_ok=True)
        raise UploadError(f"엑셀 파일을 읽을 수 없습니다: {e}") from None
    conn.execute("INSERT INTO revisions(document_id, version_no, file_path, created_at, created_by) VALUES (?,?,?,?,?)",
                 (document["id"], ver, to_rel(path), now_str(), actor))
    register_file(path)
    audit.log(conn, actor, "FILE_NEW_VERSION", "document", document["id"],
              {"version": ver, "file_name": Path(filename.replace("\\", "/")).name[:120], "sha256": sha[:12]})
    return {"status": "added", "version": ver}


def dedupe(conn, actor="system(중복 정리)", apply=True):
    """같은 ESRM 요청·귀속연도에 문서가 여러 개면 작업을 가장 많이 한 문서 하나만 남기고 나머지는 삭제(복구 가능)한다.
    작업량 = 수정 이력 + 이슈 처리 기록 + 보완 요청 수, 같으면 최근 문서. → [{"keep": id, "removed": [ids], ...}]"""
    from app.db import rows
    groups = {}
    for d in rows(conn, "SELECT * FROM documents WHERE deleted_at IS NULL ORDER BY id"):
        groups.setdefault((d["esrm_request_no"], d["tax_year"]), []).append(d)
    out = []
    for (req, ty), docs in groups.items():
        if len(docs) < 2:
            continue

        def work(d):
            n = lambda sql: conn.execute(sql, (d["id"],)).fetchone()[0]
            return (n("SELECT COUNT(*) FROM change_log WHERE document_id=?")
                    + n("SELECT COUNT(*) FROM issue_events e JOIN issues i ON i.id=e.issue_id WHERE i.document_id=?")
                    + n("SELECT COUNT(*) FROM requests WHERE document_id=?"), d["id"])
        keep = max(docs, key=work)
        removed = [d["id"] for d in docs if d["id"] != keep["id"]]
        out.append({"request_no": req, "tax_year": ty, "keep": keep["id"], "removed": removed})
        if apply:
            for rid in removed:
                conn.execute("UPDATE documents SET deleted_at=?, deleted_by=? WHERE id=?", (now_str(), actor, rid))
                audit.log(conn, actor, "DOCUMENT_DEDUPE", "document", rid, {"request_no": req, "kept": keep["id"]})
    return out


def mismatched_client(conn, actor="system(중복 정리)", apply=True):
    """요청의 고객사와 원본 파일 안의 고객사코드가 다른 문서(다른 회사 파일이 잘못 들어간 경우)를 찾아 삭제(복구 가능)한다.
    → [{"id", "request_no", "client_code", "file_clients"}]"""
    from app.db import rows, storage_path
    out = []
    for d in rows(conn, "SELECT * FROM documents WHERE deleted_at IS NULL ORDER BY id"):
        try:
            codes = parse_workbook(storage_path(d["stored_path"]), d["tax_year"]).client_codes
        except Exception:
            continue          # 읽을 수 없는 파일은 건드리지 않는다
        if codes and d["client_code"] not in codes:
            out.append({"id": d["id"], "request_no": d["esrm_request_no"], "client_code": d["client_code"], "file_clients": codes})
            if apply:
                conn.execute("UPDATE documents SET deleted_at=?, deleted_by=? WHERE id=?", (now_str(), actor, d["id"]))
                audit.log(conn, actor, "DOCUMENT_DEDUPE", "document", d["id"],
                          {"request_no": d["esrm_request_no"], "reason": "client_mismatch", "file_clients": codes})
    return out


def save_upload(conn, filename, data: bytes, request_no, tax_year, actor):
    _validate(filename, data)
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
