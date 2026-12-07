"""검수 리포트 엑셀(요약·오류목록·근거룰). 개인정보는 마스킹."""
import io

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from app.db import loads, one, rows
from app.services import privacy
from app.services.fixing.safety import labels
from app.services.inspection.explainer import fmt_value

STATUS_KO = {"pending": "대기", "approved": "승인", "skipped": "건너뜀", "fixed": "수정됨", "auto_fixed": "자동 수정됨",
             "reverted": "되돌림"}
GRADE_KO = {"high": "높음", "medium": "중간", "low": "낮음"}


def _head(ws, cols):
    ws.append(cols)
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDEBF7")


def build(conn, run_id) -> bytes:
    run = one(conn, "SELECT * FROM inspection_runs WHERE id=?", (run_id,))
    doc = one(conn, "SELECT * FROM documents WHERE id=?", (run["document_id"],))
    fs = rows(conn, "SELECT * FROM findings WHERE run_id=? ORDER BY seq", (run_id,))
    snap = loads(run["rule_snapshot"], {})
    wb = Workbook()
    ws = wb.active
    ws.title = "요약"
    for k, v in (("문서", doc["original_name"]), ("ESRM 요청 번호", doc["esrm_request_no"]), ("고객사", doc["client_code"]),
                 ("귀속연도", doc["tax_year"]), ("검수 실행", run["run_code"]), ("기준 세트", snap.get("label")),
                 ("결과 해시", run["result_hash"]), ("직원 수", run["employee_count"]), ("오류 수", len(fs)),
                 ("영향 금액 합계(산정 가능분)", sum(f["impact_amount"] or 0 for f in fs)),
                 ("신뢰도 높음/중간/낮음", "/".join(str(sum(1 for f in fs if f["confidence_grade"] == g)) for g in ("high", "medium", "low"))),
                 ("안내", "본 리포트는 검수 보조 자료이며 최종 판단과 책임은 담당자에게 있습니다.")):
        ws.append([k, v])
    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 70
    ws2 = wb.create_sheet("오류목록")
    _head(ws2, ["번호", "룰 ID", "룰 버전", "시트", "셀", "사번", "오류 설명", "현재 값", "제안 값", "영향 금액", "신뢰도", "점수",
                "근거 출처", "자동 수정 제외 사유", "상태"])
    for f in fs:
        ws2.append([f["seq"], f["rule_id"], f["rule_version"], f["sheet"], f["cell"], f["row_key_masked"],
                    privacy.mask_text(f["description"]), fmt_value(loads(f["current_value"])),
                    fmt_value(loads(f["suggested_value"])) if f["suggested_value"] is not None else "(확인 필요)",
                    f["impact_amount"], GRADE_KO.get(f["confidence_grade"]), f["confidence_score"], f["source_ref"],
                    ", ".join(labels(loads(f["auto_excluded_reasons"], []))), STATUS_KO.get(f["status"], f["status"])])
    for col, w in zip("ABCDEFGHIJKLMNO", (6, 8, 8, 10, 8, 8, 50, 16, 16, 12, 8, 8, 28, 36, 10)):
        ws2.column_dimensions[col].width = w
    ws3 = wb.create_sheet("근거룰")
    _head(ws3, ["룰 ID", "룰명", "룰 버전", "분류", "근거", "공제 요건 판단", "자동 수정 가능"])
    for r in rows(conn, "SELECT * FROM rules ORDER BY rule_id"):
        ws3.append([r["rule_id"], r["name"], snap.get("rules", {}).get(r["rule_id"], 1), r["category"],
                    f"{r['source_ref']} ({r['source_doc']})", "예" if r["is_eligibility"] else "", "예" if r["auto_fixable"] else ""])
    for col, w in zip("ABCDEFG", (8, 28, 8, 10, 50, 12, 12)):
        ws3.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
