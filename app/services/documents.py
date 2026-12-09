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


# ── 요청 종류와 작업 문서 ─────────────────────────────────────
# 고객사·귀속연도 1건 = 작업 문서 1개. 검수 요청이 문서를 만들고, 재검수 요청은 같은 문서의 다음 회차(새 판)다.
# 문의 등 다른 요청은 검수 문서를 갖지 않는다. 완료·취소된 요청에는 새 작업을 받지 않는다.
DONE_REQUEST_STATUSES = ("완료", "취소")


def request_kind(req):
    t = (req or {}).get("request_type") or ""
    if "재검수" in t:
        return "reinspect"
    if "검수" in t:
        return "inspect"
    return "other"


def request_tax_year(req):
    """요청의 귀속연도. 요청에 적힌 값이 우선이고, 없으면 접수일로 추정한다
    (연말정산은 귀속연도 다음 해 1~2월에 하므로 7월 이후 접수는 그해, 그 전은 전년 귀속)."""
    if (req or {}).get("tax_year"):
        return int(req["tax_year"])
    at = str((req or {}).get("requested_at") or "")
    try:
        y, m = int(at[:4]), int(at[5:7])
    except ValueError:
        return None
    return y if m >= 7 else y - 1


def document_for(conn, client_code, tax_year):
    """고객사·귀속연도의 작업 문서(삭제 제외, 여럿이면 가장 최근)."""
    return one(conn, "SELECT * FROM documents WHERE client_code=? AND tax_year=? AND deleted_at IS NULL "
                     "ORDER BY id DESC LIMIT 1", (client_code, int(tax_year)))


def request_target(conn, request_no):
    """새 작업을 받을 요청인지 확인 → (요청, 귀속연도, 기존 문서 또는 None). 받을 수 없으면 UploadError."""
    req = esrm_service.adapter(conn).get_request(conn, (request_no or "").strip())
    if req is None:
        raise UploadError("ESRM 요청 번호를 찾을 수 없습니다")
    kind, ty = request_kind(req), request_tax_year(req)
    if kind == "other":
        raise UploadError(f"'{req['request_type']}' 요청에는 검수 문서를 만들지 않습니다. 검수 또는 재검수 요청을 고르세요.")
    if req.get("status") in DONE_REQUEST_STATUSES:
        raise UploadError(f"이미 {req['status']}된 요청이라 새 작업을 받지 않습니다.")
    if ty is None:
        raise UploadError("요청의 귀속연도를 알 수 없습니다")
    doc = document_for(conn, req["client_code"], ty)
    if kind == "reinspect" and doc is None:
        raise UploadError(f"{req.get('client_name') or req['client_code']}의 {ty} 귀속 검수 문서가 아직 없습니다. "
                          "재검수는 검수 문서의 다음 회차이므로, 먼저 검수 요청으로 올리세요.")
    return req, ty, doc


def workable_requests(conn, reqs):
    """새 작업 선택 목록에 보일 요청(검수, 또는 검수 문서가 이미 있는 재검수). 각 요청에 tax_year를 붙인다."""
    out = []
    for r in reqs:
        kind, ty = request_kind(r), request_tax_year(r)
        if kind == "other" or r.get("status") in DONE_REQUEST_STATUSES or ty is None:
            continue
        if kind == "reinspect" and document_for(conn, r["client_code"], ty) is None:
            continue
        out.append(dict(r, tax_year=ty))
    return out


def _check_file(path, tax_year, client_code):
    """양식 확인 + 파일 안 고객사코드가 요청 고객사와 같은지(다른 회사 파일이 섞여 들어오지 않게)."""
    codes = parse_workbook(path, int(tax_year)).client_codes
    if codes and client_code not in codes:
        raise UploadError(f"파일 안 고객사코드({', '.join(codes)})가 이 요청의 고객사({client_code})와 다릅니다. "
                          "다른 회사 파일이 아닌지 확인하세요.")


def add_version(conn, document, filename, data: bytes, actor, request_no=None):
    """같은 고객사·귀속연도에 엑셀을 다시 올리면(재검수 포함) 새 문서가 아니라 그 문서의 새 판으로 넣는다.
    원본·이전 판은 그대로 남고, 처리 기록(이슈·요청)은 이어진다. → {"status": "same"|"added", "version": n}"""
    from app.services.fixing import fixer
    _validate(filename, data)
    if document.get("closed_at"):
        raise UploadError("마감된 문서라 새 파일을 받을 수 없습니다. 재검수라면 관리자가 문서 화면에서 마감을 해제한 뒤 다시 올리세요.")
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
        _check_file(path, document["tax_year"], document["client_code"])
    except (TemplateError, UploadError):
        path.unlink(missing_ok=True)
        raise
    except Exception as e:
        path.unlink(missing_ok=True)
        raise UploadError(f"엑셀 파일을 읽을 수 없습니다: {e}") from None
    request_no = request_no or document.get("latest_request_no") or document["esrm_request_no"]
    conn.execute("UPDATE documents SET latest_request_no=? WHERE id=?", (request_no, document["id"]))
    conn.execute("INSERT INTO revisions(document_id, version_no, file_path, created_at, created_by) VALUES (?,?,?,?,?)",
                 (document["id"], ver, to_rel(path), now_str(), actor))
    register_file(path)
    audit.log(conn, actor, "FILE_NEW_VERSION", "document", document["id"],
              {"version": ver, "request_no": request_no, "file_name": Path(filename.replace("\\", "/")).name[:120], "sha256": sha[:12]})
    esrm_service.record(conn, request_no, "INSPECTION_REQUESTED",
                        {"document_ref": document["id"], "version": ver, "file_hash12": sha[:12], "tax_year": int(document["tax_year"]),
                         "approver": actor}, client_code=document["client_code"])
    return {"status": "added", "version": ver}


def dedupe(conn, actor="system(중복 정리)", apply=True):
    """같은 고객사·귀속연도에 문서가 여러 개면 작업을 가장 많이 한 문서 하나만 남기고 나머지는 삭제(복구 가능)한다.
    작업량 = 수정 이력 + 이슈 처리 기록 + 보완 요청 수, 같으면 최근 문서. → [{"keep": id, "removed": [ids], ...}]"""
    from app.db import rows
    groups = {}
    for d in rows(conn, "SELECT * FROM documents WHERE deleted_at IS NULL ORDER BY id"):
        groups.setdefault((d["client_code"], d["tax_year"]), []).append(d)
    out = []
    for (client, ty), docs in groups.items():
        if len(docs) < 2:
            continue

        def work(d):
            n = lambda sql: conn.execute(sql, (d["id"],)).fetchone()[0]
            return (n("SELECT COUNT(*) FROM change_log WHERE document_id=?")
                    + n("SELECT COUNT(*) FROM issue_events e JOIN issues i ON i.id=e.issue_id WHERE i.document_id=?")
                    + n("SELECT COUNT(*) FROM requests WHERE document_id=?"), d["id"])
        keep = max(docs, key=work)
        removed = [d["id"] for d in docs if d["id"] != keep["id"]]
        out.append({"client_code": client, "tax_year": ty, "keep": keep["id"], "removed": removed})
        if apply:
            for rid in removed:
                conn.execute("UPDATE documents SET deleted_at=?, deleted_by=? WHERE id=?", (now_str(), actor, rid))
                audit.log(conn, actor, "DOCUMENT_DEDUPE", "document", rid, {"client_code": client, "tax_year": ty, "kept": keep["id"]})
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
        _check_file(path, tax_year, req["client_code"])
    except (TemplateError, UploadError):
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
