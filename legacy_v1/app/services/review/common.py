"""검수 공통: 컨텍스트·숫자 변환·오류(Finding) 생성.

검수는 코드와 룰만으로 수행한다(난수·현재 시각·LLM 미사용) → 같은 입력이면 같은 결과.
"""
import re
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal

RRN_FORMAT = re.compile(r"^\d{6}-\d{7}$")
CONF_RANK = {"high": 3, "medium": 2, "low": 1}


@dataclass
class Ctx:
    data: dict
    rules: dict           # rule_id -> parsed rule (해당 귀속연도 active)
    tax_year: int
    settings: dict
    template: dict
    findings: list = field(default_factory=list)

    def sheet(self, key):
        return self.data["sheets"].get(key, [])

    def sheet_name(self, key):
        return self.data["sheet_names"][key]

    def cell(self, key, fld, row):
        col = self.data["columns"].get(key, {}).get(fld)
        return f"{col}{row['_row']}" if col else f"?{row['_row']}"

    def employees(self):
        return {str(r.get("emp_no")): r for r in self.sheet("employees") if r.get("emp_no") is not None}

    def deductions_by_emp(self):
        out = {}
        for r in self.sheet("deductions"):
            out.setdefault(str(r.get("emp_no")), []).append(r)
        return out

    def add(self, check_type, key, row, fld, code, desc, rule=None, current=None, suggested=None,
            impact=None, confidence="high", note=None):
        conf = confidence
        if rule and rule.get("is_sample"):
            conf = "low"  # 샘플값(검증 필요) 룰 기반 판단은 신뢰도 낮음
        sugg = suggested
        if sugg is not None and (rule is None or not (rule.get("source_url") or rule.get("source_ref"))):
            sugg = None   # 근거 출처가 없는 수정안은 만들지 않는다
            desc = desc + " (근거 출처 미등록으로 수정안 없음)"
        self.findings.append({
            "check_type": check_type,
            "sheet": self.sheet_name(key),
            "sheet_key": key,
            "cell": self.cell(key, fld, row),
            "row": row["_row"],
            "row_key": None if row.get("emp_no") is None else str(row.get("emp_no")),
            "field": fld,
            "error_code": code,
            "description": desc,
            "rule_id": rule["rule_id"] if rule else None,
            "rule_version": rule["version"] if rule else None,
            "source_ref": rule.get("source_ref") if rule else None,
            "source_url": rule.get("source_url") if rule else None,
            "current_value": fmt(current),
            "suggested_value": None if sugg is None else fmt(sugg),
            "impact_amount": None if impact is None else int(impact),
            "confidence": conf,
            "rule_is_sample": bool(rule and rule.get("is_sample")),
            "note": note,
        })


def is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def num(v):
    """숫자면 Decimal, 아니면 None. 문자열 숫자('1,000')는 형식 오류로 보고 None."""
    if is_num(v):
        return Decimal(str(v))
    return None


def floor_won(x) -> int:
    return int(Decimal(str(x)).quantize(Decimal("1"), rounding=ROUND_DOWN))


def fmt(v):
    if v is None:
        return None
    if isinstance(v, Decimal):
        v = int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, float) and v.is_integer() and abs(v) >= 1:
        v = int(v)
    return str(v)


def compare(op, a, b) -> bool:
    return {"<=": a <= b, "<": a < b, ">=": a >= b, ">": a > b, "==": a == b}[op]


def find_rule(ctx: Ctx, ftype: str):
    for r in ctx.rules.values():
        if r["formula"].get("type") == ftype:
            return r
    return None


def won(v) -> str:
    try:
        return f"{int(v):,}원"
    except (TypeError, ValueError):
        return str(v)
