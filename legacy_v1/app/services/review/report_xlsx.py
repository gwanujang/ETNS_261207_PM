"""검수 리포트 엑셀(요약·오류 목록·근거 룰). 개인정보는 마스킹한다."""
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app.db import loads, now_str
from app.services.privacy import mask_text
from app.services.review.explain import CONF_LABEL, STATUS_LABEL, TYPE_LABEL
from app.services.review.policy import labels
from config.settings import DISCLAIMER, from_rel


def _header(ws, cols):
    ws.append(cols)
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDEBF7")


def build(conn, run_id: int):
    run = conn.execute("SELECT * FROM review_runs WHERE id=?", (run_id,)).fetchone()
    findings = conn.execute("SELECT * FROM review_findings WHERE run_id=? ORDER BY seq", (run_id,)).fetchall()
    wb = Workbook()
    ws = wb.active
    ws.title = "요약"
    rows = [
        ("검수 리포트", run["run_code"]), ("원본 파일", run["original_filename"]), ("귀속연도", run["tax_year"]),
        ("검수 시각", run["created_at"]), ("리포트 생성", now_str()), ("오류 건수", run["error_count"]),
        ("영향 금액 합계(원)", run["total_impact"]), ("결과 해시", run["result_hash"]), ("적용 룰 버전", run["rule_snapshot"]),
    ]
    for t in ("CALC", "RULE", "INPUT", "ANOMALY"):
        rows.append((f"  {TYPE_LABEL[t]}", sum(1 for f in findings if f["check_type"] == t)))
    for s in ("pending", "fixed", "skipped"):
        rows.append((f"  상태: {STATUS_LABEL[s]}", sum(1 for f in findings if f["status"] == s)))
    rows.append(("", ""))
    rows.append(("안내", DISCLAIMER))
    for r in rows:
        ws.append(list(r))
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 80
    ws["A1"].font = Font(bold=True, size=14)

    ws2 = wb.create_sheet("오류 목록")
    _header(ws2, ["번호", "시트", "셀", "사번", "유형", "오류코드", "설명", "근거 룰", "룰 버전", "근거 출처", "출처 링크",
                  "현재 값", "제안 값", "영향 금액", "신뢰도", "확인 필요 사유", "상태", "처리자", "처리 시각"])
    for f in findings:
        ws2.append([f["seq"], f["sheet"], f["cell"], f["row_key"], TYPE_LABEL[f["check_type"]], f["error_code"],
                    mask_text(f["description"]), f["rule_id"], f["rule_version"], f["source_ref"], f["source_url"],
                    mask_text(f["current_value"]), mask_text(f["suggested_value"]), f["impact_amount"],
                    CONF_LABEL[f["confidence"]], ", ".join(labels(loads(f["confirm_reasons"], []))),
                    STATUS_LABEL[f["status"]], f["decided_by"], f["decided_at"]])
    for col, w in zip("ABCDEFGHIJKLMNOPQRS", (6, 10, 7, 8, 14, 18, 70, 8, 7, 30, 30, 14, 14, 12, 7, 40, 8, 12, 18)):
        ws2.column_dimensions[col].width = w
    for row in ws2.iter_rows(min_row=2, min_col=7, max_col=7):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")

    ws3 = wb.create_sheet("근거 룰")
    _header(ws3, ["룰 ID", "버전", "항목명", "귀속연도", "시행일", "근거 출처", "출처 링크", "샘플값 여부", "산식(JSON)"])
    snapshot = loads(run["rule_snapshot"], {}) or {}
    for rid, ver in sorted(snapshot.items()):
        r = conn.execute("SELECT * FROM rules WHERE rule_id=? AND version=?", (rid, ver)).fetchone()
        if r:
            ws3.append([rid, ver, r["item_name"], r["tax_year"], r["effective_date"], r["source_ref"], r["source_url"],
                        "샘플값(검증 필요)" if r["is_sample"] else "검증됨", r["formula"]])
    for col, w in zip("ABCDEFGHI", (8, 6, 30, 9, 11, 34, 30, 16, 80)):
        ws3.column_dimensions[col].width = w

    out = from_rel(run["stored_path"]).parent / f"report_{run['run_code']}.xlsx"
    wb.save(out)
    return out
