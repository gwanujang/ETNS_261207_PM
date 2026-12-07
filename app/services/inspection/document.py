"""연말정산 결과 엑셀(1개 양식) 파싱. 헤더명으로 열을 찾고(config/xlsx_template.json), 행·셀 위치를 보존한다."""
import re
from dataclasses import dataclass, field
from datetime import date, datetime

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from config.settings import load_config


class TemplateError(Exception):
    """양식 불일치(누락 시트·헤더). problems: 사람이 읽을 문장 목록."""

    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


def template():
    return load_config("xlsx_template")


@dataclass
class Row:
    sheet_key: str
    sheet_name: str
    row: int
    values: dict
    letters: dict

    def get(self, key):
        return self.values.get(key)

    def cell(self, key) -> str:
        return f"{self.letters.get(key, '?')}{self.row}"

    def text(self, key) -> str:
        v = self.values.get(key)
        if v is None:
            return ""
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        return str(v).strip()

    def num(self, key):
        """숫자로 해석(쉼표·공백 허용). 해석 불가·빈 값이면 None."""
        return to_number(self.values.get(key))

    def flag(self, key) -> bool:
        return self.text(key).upper() in ("Y", "YES", "O", "1", "TRUE", "예")

    def is_blank(self, key) -> bool:
        return self.text(key) == ""


@dataclass
class Document:
    tax_year: int
    sheets: dict = field(default_factory=dict)       # sheet_key -> [Row]
    letters: dict = field(default_factory=dict)      # sheet_key -> {col_key: letter}

    def rows(self, sheet_key):
        return self.sheets.get(sheet_key, [])

    def by_emp(self, sheet_key):
        out = {}
        for r in self.rows(sheet_key):
            out.setdefault(r.text("emp_no"), []).append(r)
        return out

    @property
    def client_codes(self):
        return sorted({r.text("client_code") for r in self.rows("employees") if r.text("client_code")})


_NUM_RE = re.compile(r"^-?[\d,]+(\.\d+)?$")


def to_number(v):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v) if float(v).is_integer() else float(v)
    s = str(v).strip().replace(" ", "")
    if not s or not _NUM_RE.match(s):
        return None
    f = float(s.replace(",", ""))
    return int(f) if f.is_integer() else f


def is_clean_number(v) -> bool:
    """셀에 숫자 타입으로 들어 있는지(문자열 숫자는 형식 오류)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def to_date(v):
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%Y.%m.%d", "%Y/%m/%d", "%Y%m%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def birth_year(rrn):
    d = re.sub(r"\D", "", "" if rrn is None else str(rrn))
    if len(d) != 13:
        return None
    g = d[6]
    century = {"1": 1900, "2": 1900, "5": 1900, "6": 1900, "3": 2000, "4": 2000, "7": 2000, "8": 2000,
               "9": 1800, "0": 1800}.get(g)
    if century is None:
        return None
    return century + int(d[:2])


def age_in(rrn, tax_year):
    """과세기간 기준 연령 = 귀속연도 - 출생연도."""
    by = birth_year(rrn)
    return None if by is None else tax_year - by


def rrn_problem(rrn):
    """주민번호 형식 문제(없으면 None). 2020년 10월 이후 번호는 검증번호 규칙이 없어 형식·생년월일만 본다."""
    s = "" if rrn is None else str(rrn).strip()
    if not s:
        return "주민등록번호 누락"
    if not re.fullmatch(r"\d{6}-?\d{7}", s):
        return "주민등록번호 형식 오류(13자리 숫자)"
    d = s.replace("-", "")
    by = birth_year(d)
    if by is None:
        return "주민등록번호 성별·세기 자리 오류"
    try:
        date(by, int(d[2:4]), int(d[4:6]))
    except ValueError:
        return "주민등록번호 생년월일 오류"
    return None


def parse_workbook(path, tax_year: int) -> Document:
    wb = load_workbook(path, data_only=True, read_only=False)
    try:
        return parse_sheets({ws.title: ws for ws in wb.worksheets}, tax_year)
    finally:
        wb.close()


def parse_sheets(worksheets: dict, tax_year: int) -> Document:
    tpl = template()
    problems = []
    doc = Document(tax_year=tax_year)
    for key, spec in tpl["sheets"].items():
        ws = worksheets.get(spec["name"])
        if ws is None:
            problems.append(f"시트 누락: '{spec['name']}'")
            continue
        header = {}
        for idx, c in enumerate(next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ()), start=1):
            if c is not None and str(c).strip():
                header[str(c).strip()] = idx
        letters = {}
        for col_key, title in spec["columns"].items():
            if title in header:
                letters[col_key] = get_column_letter(header[title])
            elif col_key in spec["required"]:
                problems.append(f"'{spec['name']}' 시트에 필수 헤더 '{title}' 없음")
        doc.letters[key] = letters
        rows = []
        for r_idx, values in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            if values is None or all(v is None or str(v).strip() == "" for v in values):
                continue
            vals = {}
            for col_key, title in spec["columns"].items():
                if title in header:
                    i = header[title] - 1
                    vals[col_key] = values[i] if i < len(values) else None
            rows.append(Row(key, spec["name"], r_idx, vals, letters))
        doc.sheets[key] = rows
    if problems:
        raise TemplateError(problems)
    return doc


def document_from_dict(data: dict, tax_year: int) -> Document:
    """회귀 케이스용: {sheet_key: [ {col_key: value}, ... ]} → Document (2행부터, 템플릿 열 순서)."""
    tpl = template()
    doc = Document(tax_year=tax_year)
    for key, spec in tpl["sheets"].items():
        letters = {ck: get_column_letter(i) for i, ck in enumerate(spec["columns"], start=1)}
        doc.letters[key] = letters
        doc.sheets[key] = [Row(key, spec["name"], i, dict(v), letters)
                           for i, v in enumerate(data.get(key, []), start=2)]
    return doc
