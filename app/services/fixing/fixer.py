"""수정 반영: 원본은 그대로 두고 새 버전 파일을 만든다. 변경 이력 시트·항목별 되돌리기."""
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill

from app.db import dumps, loads, now_str, one, rows
from app.services import audit, esrm_service
from app.services.inspection.document import to_number
from app.db import register_file, storage_path
from config.settings import STORAGE_DIR, load_config, to_rel

METHOD_KO = {"confirm": "확인 후 수정", "bulk": "일괄 승인", "auto": "자동 수정", "manual_edited": "직접 수정",
             "revert": "되돌리기"}


class FixError(Exception):
    pass


def current_file(conn, document):
    rev = one(conn, "SELECT * FROM revisions WHERE document_id=? ORDER BY version_no DESC LIMIT 1", (document["id"],))
    return (storage_path(rev["file_path"]) if rev else storage_path(document["stored_path"])), (rev["version_no"] if rev else 1)


def _coerce(value):
    n = to_number(value) if not isinstance(value, bool) else None
    return n if n is not None else value


def _write_changelog_sheet(conn, wb, document_id):
    name = load_config("xlsx_template")["changelog_sheet"]
    if name in wb.sheetnames:
        del wb[name]
    ws = wb.create_sheet(name)
    head = ["번호", "시트", "셀", "이전 값", "수정 값", "근거 룰", "룰 버전", "기준 세트", "수정 방식", "승인자", "시각"]
    ws.append(head)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDEBF7")
    for i, ch in enumerate(rows(conn, "SELECT * FROM change_log WHERE document_id=? ORDER BY id", (document_id,)), start=1):
        ws.append([i, ch["sheet"], ch["cell"], _plain(loads(ch["old_value"])), _plain(loads(ch["new_value"])),
                   ch["rule_id"] or "", ch["rule_version"] or "", ch["rule_set_label"] or "",
                   METHOD_KO.get(ch["method"], ch["method"]), ch["actor"] or "", ch["created_at"]])
    for col, w in zip("ABCDEFGHIJK", (6, 10, 8, 16, 16, 8, 8, 12, 12, 10, 20)):
        ws.column_dimensions[col].width = w


def _plain(v):
    from app.services import privacy
    return privacy.mask_text(v) if isinstance(v, str) else v


def _new_revision(conn, document, version_no, actor):
    orig = Path(document["original_name"]).stem
    folder = STORAGE_DIR / f"doc_{document['id']:06d}" / "revised"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{_safe(orig)}_v{version_no}.xlsx"
    cur = conn.execute("INSERT INTO revisions(document_id, version_no, file_path, created_at, created_by) VALUES (?,?,?,?,?)",
                       (document["id"], version_no, to_rel(path), now_str(), actor))
    register_file(path)
    return cur.lastrowid, path


def _safe(name):
    keep = "".join(ch if ch.isalnum() or ch in "-_ ()" else "_" for ch in name).strip()
    return keep[:60] or "document"


def apply_fixes(conn, run_id, finding_ids, method, actor, edited=None):
    """승인된 오류들의 제안 값을 새 버전 파일에 반영. → {revision_id, applied:[...], skipped:[(id, 사유)]}"""
    edited = edited or {}
    run = one(conn, "SELECT * FROM inspection_runs WHERE id=?", (run_id,))
    document = one(conn, "SELECT * FROM documents WHERE id=?", (run["document_id"],))
    label = loads(run["rule_snapshot"], {}).get("label")
    src, cur_ver = current_file(conn, document)
    wb = load_workbook(src)
    applied, skipped, touched = [], [], set()
    pending = []
    for fid in finding_ids:
        f = one(conn, "SELECT * FROM findings WHERE id=? AND run_id=?", (fid, run_id))
        if f is None:
            skipped.append((fid, "오류를 찾을 수 없음"))
            continue
        if f["status"] != "pending":
            skipped.append((fid, "이미 처리됨"))
            continue
        new = edited.get(fid)
        if new is None:
            if f["suggested_value"] is None:
                skipped.append((fid, "제안 값 없음"))
                continue
            new = loads(f["suggested_value"])
        else:
            new = _coerce(new)
        if (f["sheet"], f["cell"]) in touched:
            skipped.append((fid, "같은 셀의 다른 수정과 겹침(재검수 후 처리)"))
            continue
        if f["sheet"] not in wb.sheetnames:
            skipped.append((fid, "시트 없음"))
            continue
        cell = wb[f["sheet"]][f["cell"]]
        if cell.data_type == "f" or (isinstance(cell.value, str) and cell.value.startswith("=")):
            skipped.append((fid, "수식 셀은 자동으로 바꾸지 않습니다(직접 확인 필요)"))
            continue
        old = cell.value
        cell.value = new
        touched.add((f["sheet"], f["cell"]))
        m = "manual_edited" if fid in edited else method
        pending.append((f, old, new, m))
    if not pending:
        wb.close()
        return {"revision_id": None, "applied": [], "skipped": skipped}
    rev_id, path = _new_revision(conn, document, cur_ver + 1, actor)
    ts = now_str()
    for f, old, new, m in pending:
        conn.execute(
            "INSERT INTO change_log(document_id, finding_id, revision_id, sheet, cell, old_value, new_value, original_suggestion, "
            "rule_id, rule_version, rule_set_label, method, actor, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (document["id"], f["id"], rev_id, f["sheet"], f["cell"], dumps(old), dumps(new), f["suggested_value"],
             f["rule_id"], f["rule_version"], label, m, actor, ts))
        conn.execute("UPDATE findings SET status=?, decided_by=?, decided_at=? WHERE id=?",
                     ("auto_fixed" if m == "auto" else "fixed", actor, ts, f["id"]))
        applied.append(f["id"])
    _write_changelog_sheet(conn, wb, document["id"])
    wb.save(path)
    wb.close()
    audit.log(conn, actor, "FIX_AUTO" if method == "auto" else "FIX_APPROVE", "document", document["id"],
              {"run": run["run_code"], "findings": applied, "method": method, "revision": cur_ver + 1})
    event = "AUTO_FIXED" if method == "auto" else "FIX_APPROVED"
    esrm_service.record(conn, document["esrm_request_no"], event,
                        esrm_service.fix_payload(conn, run, applied, method, actor), client_code=document["client_code"])
    return {"revision_id": rev_id, "applied": applied, "skipped": skipped}


def skip(conn, run_id, finding_ids, actor):
    ts = now_str()
    done = []
    for fid in finding_ids:
        cur = conn.execute("UPDATE findings SET status='skipped', decided_by=?, decided_at=? WHERE id=? AND run_id=? AND status='pending'",
                           (actor, ts, fid, run_id))
        if cur.rowcount:
            done.append(fid)
    if done:
        audit.log(conn, actor, "FIX_SKIP", "inspection_run", run_id, {"findings": done})
    return done


def reverted_ids(conn, document_id):
    return {r["reverts_change_id"] for r in rows(conn, "SELECT reverts_change_id FROM change_log WHERE document_id=? AND reverts_change_id IS NOT NULL", (document_id,))}


def revert_change(conn, change_id, actor):
    ch = one(conn, "SELECT * FROM change_log WHERE id=?", (change_id,))
    if ch is None or ch["method"] == "revert":
        raise FixError("되돌릴 수 없는 이력입니다")
    if change_id in reverted_ids(conn, ch["document_id"]):
        raise FixError("이미 되돌린 이력입니다")
    document = one(conn, "SELECT * FROM documents WHERE id=?", (ch["document_id"],))
    src, cur_ver = current_file(conn, document)
    wb = load_workbook(src)
    cell = wb[ch["sheet"]][ch["cell"]]
    restored = loads(ch["old_value"])
    current = cell.value
    cell.value = restored
    rev_id, path = _new_revision(conn, document, cur_ver + 1, actor)
    conn.execute(
        "INSERT INTO change_log(document_id, finding_id, revision_id, sheet, cell, old_value, new_value, original_suggestion, "
        "rule_id, rule_version, rule_set_label, method, reverts_change_id, actor, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (document["id"], ch["finding_id"], rev_id, ch["sheet"], ch["cell"], dumps(current), dumps(restored), None,
         ch["rule_id"], ch["rule_version"], ch["rule_set_label"], "revert", change_id, actor, now_str()))
    if ch["finding_id"]:
        conn.execute("UPDATE findings SET status='pending', decided_by=NULL, decided_at=NULL WHERE id=?", (ch["finding_id"],))
    _write_changelog_sheet(conn, wb, document["id"])
    wb.save(path)
    wb.close()
    audit.log(conn, actor, "FIX_REVERT", "document", document["id"], {"change_id": change_id, "revision": cur_ver + 1})
    return rev_id


def auto_fix_run(conn, run_id, actor="system(자동 수정)"):
    """자동 수정 모드: 제외 사유가 없는 오류만 반영."""
    ids = [f["id"] for f in rows(conn, "SELECT id, auto_excluded_reasons FROM findings WHERE run_id=? AND status='pending' ORDER BY seq", (run_id,))
           if not loads(f["auto_excluded_reasons"], [])]
    if not ids:
        return {"revision_id": None, "applied": [], "skipped": []}
    return apply_fixes(conn, run_id, ids, "auto", actor)
