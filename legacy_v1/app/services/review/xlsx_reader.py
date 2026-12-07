"""연말정산 결과 엑셀(1개 양식) 읽기. 열 위치는 config/xlsx_template.json 헤더명으로 찾는다."""
import json

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from config.settings import XLSX_TEMPLATE_PATH


class TemplateError(Exception):
    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


def load_template(path=XLSX_TEMPLATE_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _norm(v):
    if isinstance(v, str):
        v = v.strip()
        return v if v != "" else None
    return v


def read_workbook(path, template: dict = None) -> dict:
    """반환: {"sheets": {key: [row,...]}, "sheet_names": {key: 시트명}, "columns": {key: {field: 열문자}}}
    row = {"_row": 행번호, field: 값, ...}. 양식 불일치면 TemplateError."""
    template = template or load_template()
    hdr = template.get("header_row", 1)
    wb = load_workbook(path, data_only=True, read_only=False)
    problems = []
    out = {"sheets": {}, "sheet_names": {}, "columns": {}, "order": []}
    for sname, spec in template["sheets"].items():
        key = spec["key"]
        out["sheet_names"][key] = sname
        out["order"].append(sname)
        if sname not in wb.sheetnames:
            if spec.get("optional_sheet"):
                out["sheets"][key] = []
                out["columns"][key] = {}
                continue
            problems.append(f"시트 '{sname}' 없음")
            continue
        ws = wb[sname]
        headers = {}
        for c in range(1, ws.max_column + 1):
            v = _norm(ws.cell(row=hdr, column=c).value)
            if v is not None:
                headers[str(v)] = c
        colmap = {}
        for field, label in spec["columns"].items():
            if label in headers:
                colmap[field] = headers[label]
            elif field in spec.get("required", []):
                problems.append(f"'{sname}' 시트에 '{label}' 열 없음")
        out["columns"][key] = {f: get_column_letter(c) for f, c in colmap.items()}
        rows = []
        for r in range(hdr + 1, ws.max_row + 1):
            vals = {f: _norm(ws.cell(row=r, column=c).value) for f, c in colmap.items()}
            if all(v is None for v in vals.values()):
                continue
            vals["_row"] = r
            rows.append(vals)
        out["sheets"][key] = rows
    wb.close()
    if problems:
        raise TemplateError(problems)
    return out
