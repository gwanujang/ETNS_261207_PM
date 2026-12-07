"""수정 반영: 승인·일괄·자동 수정, 항목별 되돌리기.

원본 파일은 절대 수정하지 않는다. 반영할 때마다 새 버전 파일(원본명_v{n}.xlsx)을 만들고
'변경 이력' 시트를 fix_history 기준으로 다시 쓴다.
"""
import re
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill

from app.db import now_str
from app.services import audit_service, settings_service
from app.services.privacy import mask_text
from config.settings import from_rel, to_rel

CHANGE_SHEET = "변경 이력"
METHOD_LABEL = {"manual": "수동 승인", "bulk": "일괄 승인", "auto": "자동 수정"}


def _typed(v):
    if v is None:
        return None
    s = str(v)
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return s


def _safe_stem(name: str) -> str:
    stem = Path(name).stem
    stem = re.sub(r"[^\w\-가-힣 ]", "_", stem).strip() or "file"
    return stem[:50]


def _write_change_sheet(conn, wb, run_id):
    if CHANGE_SHEET in wb.sheetnames:
        del wb[CHANGE_SHEET]
    ws = wb.create_sheet(CHANGE_SHEET)
    headers = ["번호", "위치", "이전 값", "수정 값", "근거 룰", "승인자", "시각", "수정 방식", "되돌림"]
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDEBF7")
    rows = conn.execute("SELECT * FROM fix_history WHERE run_id=? ORDER BY id", (run_id,)).fetchall()
    for h in rows:
        ws.append([h["id"], f"{h['sheet']}!{h['cell']}", mask_text(h["old_value"]), mask_text(h["new_value"]),
                   f"{h['rule_id']} v{h['rule_version']}" if h["rule_id"] else "-", h["approver"], h["applied_at"],
                   METHOD_LABEL.get(h["method"], h["method"]),
                   f"되돌림({h['reverted_at']})" if h["reverted"] else ""])
    for col, w in zip("ABCDEFGHI", (6, 18, 16, 16, 14, 12, 20, 10, 22)):
        ws.column_dimensions[col].width = w


def _next_path(run) -> Path:
    base = from_rel(run["stored_path"]).parent / "revised"
    base.mkdir(parents=True, exist_ok=True)
    n = (run["revision_no"] or 1) + 1
    return base / f"{_safe_stem(run['original_filename'])}_v{n}.xlsx", n


def _load_current(run):
    src = run["current_revised_path"] or run["stored_path"]
    return load_workbook(from_rel(src))


def apply_fixes(conn, run_id: int, finding_ids, method: str, actor: str) -> int:
    run = conn.execute("SELECT * FROM review_runs WHERE id=?", (run_id,)).fetchone()
    if not run or run["status"] != "done":
        raise ValueError("검수 완료된 실행이 아닙니다.")
    ids = [int(i) for i in finding_ids]
    if not ids:
        return 0
    q = ",".join("?" * len(ids))
    findings = conn.execute(
        f"SELECT * FROM review_findings WHERE run_id=? AND id IN ({q}) AND status IN ('pending','approved') "
        f"AND suggested_value IS NOT NULL ORDER BY seq", (run_id, *ids)).fetchall()
    if not findings:
        return 0
    wb = _load_current(run)
    out_path, n = _next_path(run)
    rel_out = to_rel(out_path)
    ts = now_str()
    action = {"manual": "FIX_APPROVE", "bulk": "FIX_BULK_APPROVE", "auto": "FIX_AUTO"}[method]
    try:
        for f in findings:
            if f["sheet"] not in wb.sheetnames:
                continue
            ws = wb[f["sheet"]]
            old = ws[f["cell"]].value
            ws[f["cell"]].value = _typed(f["suggested_value"])
            conn.execute(
                """INSERT INTO fix_history(finding_id, run_id, sheet, cell, old_value, new_value, rule_id, rule_version,
                   approver, applied_at, method, revised_file) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (f["id"], run_id, f["sheet"], f["cell"], None if old is None else str(old), f["suggested_value"],
                 f["rule_id"], f["rule_version"], actor, ts, method, rel_out))
            conn.execute("UPDATE review_findings SET status='fixed', decided_by=?, decided_at=? WHERE id=?", (actor, ts, f["id"]))
            audit_service.log(conn, actor, action, "finding", f["id"],
                              {"run_id": run_id, "cell": f"{f['sheet']}!{f['cell']}", "from": None if old is None else str(old),
                               "to": f["suggested_value"], "rule": f"{f['rule_id']} v{f['rule_version']}", "file": rel_out},
                              commit=False)
        _write_change_sheet(conn, wb, run_id)
        wb.save(out_path)
        conn.execute("UPDATE review_runs SET current_revised_path=?, revision_no=? WHERE id=?", (rel_out, n, run_id))
        conn.commit()
    except Exception:
        conn.rollback()
        if out_path.exists():
            out_path.unlink()
        raise
    return len(findings)


def skip(conn, run_id: int, finding_ids, actor: str) -> int:
    ts = now_str()
    n = 0
    for fid in finding_ids:
        cur = conn.execute("UPDATE review_findings SET status='skipped', decided_by=?, decided_at=? "
                           "WHERE id=? AND run_id=? AND status='pending'", (actor, ts, int(fid), run_id))
        if cur.rowcount:
            n += 1
            audit_service.log(conn, actor, "FIX_SKIP", "finding", fid, {"run_id": run_id}, commit=False)
    conn.commit()
    return n


def reopen(conn, run_id: int, finding_id: int, actor: str):
    conn.execute("UPDATE review_findings SET status='pending', decided_by=NULL, decided_at=NULL "
                 "WHERE id=? AND run_id=? AND status='skipped'", (finding_id, run_id))
    audit_service.log(conn, actor, "FIX_REOPEN", "finding", finding_id, {"run_id": run_id}, commit=False)
    conn.commit()


def revert(conn, history_id: int, actor: str) -> str:
    h = conn.execute("SELECT * FROM fix_history WHERE id=?", (history_id,)).fetchone()
    if not h or h["reverted"]:
        raise ValueError("되돌릴 수 있는 변경 이력이 아닙니다.")
    run = conn.execute("SELECT * FROM review_runs WHERE id=?", (h["run_id"],)).fetchone()
    wb = _load_current(run)
    out_path, n = _next_path(run)
    rel_out = to_rel(out_path)
    ts = now_str()
    try:
        wb[h["sheet"]][h["cell"]].value = _typed(h["old_value"])
        conn.execute("UPDATE fix_history SET reverted=1, reverted_at=?, reverted_by=? WHERE id=?", (ts, actor, history_id))
        conn.execute("UPDATE review_findings SET status='pending', decided_by=NULL, decided_at=NULL WHERE id=?",
                     (h["finding_id"],))
        audit_service.log(conn, actor, "FIX_REVERT", "fix_history", history_id,
                          {"run_id": h["run_id"], "cell": f"{h['sheet']}!{h['cell']}", "restored": h["old_value"], "file": rel_out},
                          commit=False)
        _write_change_sheet(conn, wb, h["run_id"])
        wb.save(out_path)
        conn.execute("UPDATE review_runs SET current_revised_path=?, revision_no=? WHERE id=?", (rel_out, n, h["run_id"]))
        conn.commit()
    except Exception:
        conn.rollback()
        if out_path.exists():
            out_path.unlink()
        raise
    return rel_out


def auto_fix(conn, run_id: int) -> int:
    """자동 수정 모드: 안전 조건을 모두 통과한(requires_confirm=0) 오류만 반영."""
    s = settings_service.typed(conn)
    if s["fix_mode"] != "auto":
        return 0
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM review_findings WHERE run_id=? AND status='pending' AND requires_confirm=0 "
        "AND suggested_value IS NOT NULL ORDER BY seq", (run_id,))]
    if not ids:
        return 0
    return apply_fixes(conn, run_id, ids, "auto", f"자동수정({s['operator_name']} 설정)")
