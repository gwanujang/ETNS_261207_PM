"""시드 검수 룰 YE-01~YE-15.

모든 수치는 ctx.params(기준 DB 파라미터)에서만 읽는다. 순수 함수: 난수·현재 시각·네트워크·LLM 의존 없음.
"""
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from app.services.inspection.document import (Document, Row, age_in, is_clean_number, rrn_problem,
                                              to_date, to_number)
from app.services.privacy import normalize_rrn
from config.settings import load_config


@dataclass
class Finding:
    rule_id: str
    row: Row
    column_key: str
    current: Any
    suggested: Any = None
    impact: Optional[int] = None
    param_refs: list = field(default_factory=list)
    vars: dict = field(default_factory=dict)
    missing: int = 0
    related: list = field(default_factory=list)
    no_suggestion_reason: Optional[str] = None

    @property
    def sheet(self):
        return self.row.sheet_name

    @property
    def cell(self):
        return self.row.cell(self.column_key)


@dataclass
class Context:
    doc: Document
    params: dict                       # rule_id -> {param_key: value}
    prior_params: Optional[dict]       # 직전 귀속연도 active 파라미터(없으면 None)
    other_dependents: dict             # dependent_hash -> [{"document_id", "employee_hash"}] (같은 고객사·귀속연도 다른 문서)
    hash_fn: Callable[[str], str]

    @property
    def tax_year(self):
        return self.doc.tax_year

    def p(self, rule_id, key):
        return self.params.get(rule_id, {}).get(key)


def _items():
    return load_config("deduction_items")["items"]


def _employee_rrn(ctx):
    return {r.text("emp_no"): normalize_rrn(r.text("rrn")) for r in ctx.doc.rows("employees")}


def _dependents_of(ctx):
    """사번 → {주민번호(숫자): 부양가족 Row}"""
    out = {}
    for r in ctx.doc.rows("dependents"):
        out.setdefault(r.text("emp_no"), {})[normalize_rrn(r.text("rrn"))] = r
    return out


def _income_fail(ctx, r: Row) -> Optional[bool]:
    inc_limit = ctx.p("YE-01", "dep_income_limit")
    wage_limit = ctx.p("YE-02", "dep_wage_only_limit")
    inc, wage = r.num("income"), r.num("wage")
    if inc is None and wage is None:
        return None
    if inc is not None and inc_limit is not None and inc > inc_limit:
        return True
    if wage is not None and wage_limit is not None and wage > wage_limit:
        return True
    return False


def _age_fail(ctx, r: Row) -> Optional[bool]:
    rel = r.text("relation")
    age = age_in(r.text("rrn"), ctx.tax_year)
    if age is None:
        return None
    if r.flag("disabled"):
        return False
    if rel in ("1", "2"):
        lim = ctx.p("YE-03", "age_parent_min")
        return lim is not None and age < lim
    if rel in ("4", "5"):
        lim = ctx.p("YE-03", "age_child_max")
        return lim is not None and age > lim
    if rel == "6":
        mx, mn = ctx.p("YE-03", "age_sibling_max"), ctx.p("YE-03", "age_sibling_min")
        if mx is None or mn is None:
            return None
        return mx < age < mn
    return False


def _basic_dependents(ctx):
    return [r for r in ctx.doc.rows("dependents") if r.text("relation") != "0" and r.flag("basic")]


# ── 요건(YE-01~07) ───────────────────────────────────────────
def ye01(ctx):
    lim = ctx.p("YE-01", "dep_income_limit")
    out = []
    if lim is None:
        return out
    for r in _basic_dependents(ctx):
        inc = r.num("income")
        if inc is not None and inc > lim:
            out.append(Finding("YE-01", r, "basic", r.text("basic"), "N", None, [("YE-01", "dep_income_limit")],
                               {"income": inc, "limit": lim}, related=[r.cell("income")]))
    return out


def ye02(ctx):
    lim = ctx.p("YE-02", "dep_wage_only_limit")
    out = []
    if lim is None:
        return out
    for r in _basic_dependents(ctx):
        wage = r.num("wage")
        if wage is not None and wage > lim:
            out.append(Finding("YE-02", r, "basic", r.text("basic"), "N", None, [("YE-02", "dep_wage_only_limit")],
                               {"wage": wage, "limit": lim}, related=[r.cell("wage")]))
    return out


def ye03(ctx):
    out = []
    keys = [("YE-03", k) for k in ("age_child_max", "age_parent_min", "age_sibling_max", "age_sibling_min")]
    for r in _basic_dependents(ctx):
        if _age_fail(ctx, r):
            age = age_in(r.text("rrn"), ctx.tax_year)
            out.append(Finding("YE-03", r, "basic", r.text("basic"), "N", None, keys,
                               {"age": age, "relation": r.text("relation")}, related=[r.cell("rrn"), r.cell("relation")]))
    return out


def ye04(ctx):
    codes = ctx.p("YE-04", "relation_codes") or {}
    cohabit = ctx.p("YE-04", "cohabit_required") or []
    out = []
    seen = {}
    for r in ctx.doc.rows("dependents"):
        rel = r.text("relation")
        if rel and codes and rel not in codes:
            out.append(Finding("YE-04", r, "relation", rel, None, None, [("YE-04", "relation_codes")],
                               {"kind": "invalid_code", "code": rel},
                               no_suggestion_reason="관계코드는 담당자가 확인해 입력해야 합니다"))
            continue
        if rel in cohabit and r.flag("basic") and not r.flag("cohabit"):
            out.append(Finding("YE-04", r, "basic", r.text("basic"), "N", None, [("YE-04", "cohabit_required")],
                               {"kind": "cohabit", "code": rel}, related=[r.cell("cohabit")]))
        if rel in ("0", "3"):
            k = (r.text("emp_no"), rel)
            if k in seen:
                out.append(Finding("YE-04", r, "relation", rel, None, None, [("YE-04", "relation_codes")],
                                   {"kind": "duplicate_self" if rel == "0" else "duplicate_spouse", "code": rel},
                                   related=[seen[k].cell("relation")],
                                   no_suggestion_reason="중복 등록 행 중 어느 쪽이 맞는지 확인이 필요합니다"))
            else:
                seen[k] = r
    return out


def ye05(ctx):
    out = []
    first = {}
    for r in _basic_dependents(ctx):
        h = ctx.hash_fn(r.text("rrn"))
        emp = r.text("emp_no")
        if h in first and first[h].text("emp_no") != emp:
            out.append(Finding("YE-05", r, "basic", r.text("basic"), "N", None, [],
                               {"kind": "in_document"}, related=[first[h].cell("basic")]))
            continue
        first.setdefault(h, r)
        others = [o for o in ctx.other_dependents.get(h, []) if o["employee_hash"] != ctx.hash_fn(emp)]
        if others:
            out.append(Finding("YE-05", r, "basic", r.text("basic"), "N", None, [],
                               {"kind": "cross_document", "documents": sorted({o["document_id"] for o in others})}))
    return out


def ye06(ctx):
    policy = ctx.p("YE-06", "deduction_target_policy") or {}
    emp_rrn = _employee_rrn(ctx)
    deps = _dependents_of(ctx)
    items = _items()
    out = []
    for r in ctx.doc.rows("deductions"):
        emp, item = r.text("emp_no"), r.text("item")
        target = normalize_rrn(r.text("target_rrn"))
        if not target or target == emp_rrn.get(emp):
            continue
        pol = policy.get(item)
        if pol is None:
            continue
        dep = deps.get(emp, {}).get(target)
        amount = r.num("amount")
        if dep is None:
            reason = "not_registered"
        else:
            inc_f, age_f = _income_fail(ctx, dep), _age_fail(ctx, dep)
            if pol.get("income") and inc_f:
                reason = "income"
            elif pol.get("age") and age_f:
                reason = "age"
            else:
                continue
        impact = int(amount) if amount is not None and items.get(item, {}).get("type") == "credit" else None
        out.append(Finding("YE-06", r, "amount", amount, 0, impact,
                           [("YE-06", "deduction_target_policy"), ("YE-01", "dep_income_limit"), ("YE-03", "age_child_max")],
                           {"item": items.get(item, {}).get("name", item), "reason": reason},
                           related=[r.cell("target_rrn")] + ([dep.cell("basic")] if dep is not None else [])))
    return out


def ye07(ctx):
    lim = ctx.p("YE-07", "senior_age_min")
    out = []
    for r in ctx.doc.rows("dependents"):
        if r.flag("senior") and lim is not None:
            age = age_in(r.text("rrn"), ctx.tax_year)
            if age is not None and age < lim:
                out.append(Finding("YE-07", r, "senior", r.text("senior"), "N", None, [("YE-07", "senior_age_min")],
                                   {"kind": "senior", "age": age, "limit": lim}))
        if r.text("relation") == "0" and r.flag("woman") and r.flag("single_parent"):
            out.append(Finding("YE-07", r, "woman", r.text("woman"), "N", None, [],
                               {"kind": "woman_single_parent"}, related=[r.cell("single_parent")]))
    return out


# ── 계산(YE-08~12) ───────────────────────────────────────────
def ye08(ctx):
    out = []
    caps = ctx.p("YE-09", "caps") or {}
    prior_caps = (ctx.prior_params or {}).get("YE-09", {}).get("caps") or {}
    for r in ctx.doc.rows("deductions"):
        item = r.text("item")
        ay = r.num("applied_year")
        ac = r.num("applied_cap")
        if ay is not None and int(ay) != ctx.tax_year:
            out.append(Finding("YE-08", r, "applied_year", int(ay), ctx.tax_year, 0, [],
                               {"kind": "year", "applied": int(ay)}))
        cur, prev = caps.get(item), prior_caps.get(item)
        if ac is not None and cur is not None and prev is not None and cur != prev and ac == prev:
            out.append(Finding("YE-08", r, "applied_cap", ac, cur, 0, [("YE-09", "caps")],
                               {"kind": "cap", "item": item, "prev": prev, "cur": cur}))
    return out


def ye09(ctx):
    caps = ctx.p("YE-09", "caps") or {}
    out = []
    for r in ctx.doc.rows("deductions"):
        item, amount = r.text("item"), r.num("amount")
        cap = caps.get(item)
        if amount is not None and cap is not None and amount > cap:
            out.append(Finding("YE-09", r, "amount", amount, cap, int(amount - cap), [("YE-09", "caps")],
                               {"item": item, "cap": cap}))
    return out


def ye10(ctx):
    caps = ctx.p("YE-09", "caps") or {}
    rates = ctx.p("YE-10", "rates") or {}
    out = []
    for r in ctx.doc.rows("deductions"):
        item, amount, base = r.text("item"), r.num("amount"), r.num("base")
        rate, cap = rates.get(item), caps.get(item)
        if rate is None:
            continue
        file_rate = r.num("rate")
        if file_rate is not None and abs(file_rate - rate) > 1e-9:
            out.append(Finding("YE-10", r, "rate", file_rate, rate, None, [("YE-10", "rates")],
                               {"kind": "rate", "item": item}))
        if amount is None or base is None:
            continue
        if cap is not None and amount > cap:
            continue  # YE-09가 처리
        expected = int(round(base * rate))
        if cap is not None:
            expected = min(expected, cap)
        if abs(amount - expected) > 1:
            out.append(Finding("YE-10", r, "amount", amount, expected, int(abs(amount - expected)),
                               [("YE-10", "rates"), ("YE-09", "caps")],
                               {"kind": "amount", "item": item, "base": base, "rate": rate}))
    return out


def _sum_by(ctx, emp, kind):
    items = _items()
    total, missing = 0, 0
    for r in ctx.doc.by_emp("deductions").get(emp, []):
        if items.get(r.text("item"), {}).get("type") == kind:
            v = r.num("amount")
            if v is None:
                missing += 1
            else:
                total += v
    return total, missing


def ye11(ctx):
    out = []
    for r in ctx.doc.rows("results"):
        emp = r.text("emp_no")
        credit, m1 = _sum_by(ctx, emp, "credit")
        cur = r.num("credit_total")
        if cur is not None and abs(cur - credit) > 1:
            out.append(Finding("YE-11", r, "credit_total", cur, int(credit), int(abs(cur - credit)), [],
                               {"kind": "credit"}, missing=m1))
        inc_items, m2 = _sum_by(ctx, emp, "income")
        parts = [r.num("earned_deduction"), r.num("personal_total")]
        cur2 = r.num("income_ded_total")
        if cur2 is not None and None not in parts:
            expected = int(parts[0] + parts[1] + inc_items)
            if abs(cur2 - expected) > 1:
                out.append(Finding("YE-11", r, "income_ded_total", cur2, expected, None, [],
                                   {"kind": "income"}, missing=m2,
                                   no_suggestion_reason=None))
    return out


def ye12(ctx):
    out = []
    for r in ctx.doc.rows("results"):
        gross, ded, base = r.num("gross"), r.num("income_ded_total"), r.num("tax_base")
        if None not in (gross, ded, base):
            exp = max(0, int(gross - ded))
            if abs(base - exp) > 1:
                out.append(Finding("YE-12", r, "tax_base", base, exp, None, [], {"kind": "tax_base"}))
        calc, credit, decided = r.num("calc_tax"), r.num("credit_total"), r.num("decided_tax")
        if None not in (calc, credit, decided):
            exp = max(0, int(calc - credit))
            if abs(decided - exp) > 1:
                out.append(Finding("YE-12", r, "decided_tax", decided, exp, int(abs(decided - exp)), [],
                                   {"kind": "decided"}))
                decided = exp  # 다음 산식은 올바른 결정세액 기준
        prepaid, settle = r.num("prepaid_tax"), r.num("settle_tax")
        if None not in (decided, prepaid, settle):
            exp = int(decided - prepaid)
            if abs(settle - exp) > 1:
                out.append(Finding("YE-12", r, "settle_tax", settle, exp, int(abs(settle - exp)), [],
                                   {"kind": "settle"}))
    return out


# ── 입력(YE-13~15) ───────────────────────────────────────────
def ye13(ctx):
    tpl = load_config("xlsx_template")["sheets"]
    out = []
    for key, spec in tpl.items():
        for r in ctx.doc.rows(key):
            for col in spec["required"]:
                if r.is_blank(col):
                    out.append(Finding("YE-13", r, col, None, None, None, [], {"kind": "required", "column": spec["columns"][col]},
                                       no_suggestion_reason="누락된 값은 원천 자료로 확인해 입력해야 합니다"))
            for col in ("rrn", "target_rrn"):
                if col in spec["columns"] and not r.is_blank(col):
                    prob = rrn_problem(r.text(col))
                    if prob:
                        out.append(Finding("YE-13", r, col, r.text(col), None, None, [], {"kind": "rrn", "problem": prob},
                                           no_suggestion_reason="주민등록번호는 원천 자료로 확인해야 합니다"))
            for col in spec["numeric"]:
                raw = r.get(col)
                if raw is None or (isinstance(raw, str) and not raw.strip()):
                    continue
                n = to_number(raw)
                if n is None:
                    out.append(Finding("YE-13", r, col, raw, None, None, [], {"kind": "not_number", "column": spec["columns"][col]},
                                       no_suggestion_reason="숫자로 해석할 수 없습니다"))
                elif n < 0 and col not in spec.get("allow_negative", []):
                    out.append(Finding("YE-13", r, col, raw, None, None, [], {"kind": "negative", "column": spec["columns"][col]},
                                       no_suggestion_reason="음수 값은 원인을 확인해야 합니다"))
                elif not is_clean_number(raw):
                    out.append(Finding("YE-13", r, col, raw, n, 0, [], {"kind": "normalize", "column": spec["columns"][col]}))
            for col in spec["dates"]:
                raw = r.get(col)
                if raw not in (None, "") and to_date(raw) is None:
                    out.append(Finding("YE-13", r, col, raw, None, None, [], {"kind": "date", "column": spec["columns"][col]},
                                       no_suggestion_reason="날짜로 해석할 수 없습니다"))
    return out


def ye14(ctx):
    th_tax, th_gross = ctx.p("YE-14", "yoy_threshold_tax"), ctx.p("YE-14", "yoy_threshold_gross")
    prior = {r.text("emp_no"): r for r in ctx.doc.rows("prior")}
    out = []
    for r in ctx.doc.rows("results"):
        p = prior.get(r.text("emp_no"))
        if p is None:
            continue
        for col, th, key in (("decided_tax", th_tax, "yoy_threshold_tax"), ("gross", th_gross, "yoy_threshold_gross")):
            cur, prev = r.num(col), p.num(col)
            if th is None or cur is None or not prev:
                continue
            ratio = (cur - prev) / prev
            if abs(ratio) > th:
                out.append(Finding("YE-14", r, col, cur, None, None, [("YE-14", key)],
                                   {"prev": prev, "ratio": round(ratio * 100, 1), "threshold": round(th * 100, 1)},
                                   related=[p.cell(col)],
                                   no_suggestion_reason="급변은 오류가 아닐 수 있어 사유 확인만 요청합니다"))
    return out


def ye15(ctx):
    out = []
    for r in ctx.doc.rows("employees"):
        ty = r.num("tax_year")
        if ty is not None and int(ty) != ctx.tax_year:
            out.append(Finding("YE-15", r, "tax_year", int(ty), ctx.tax_year, 0, [], {"kind": "year", "file": int(ty)}))
        leave = to_date(r.get("leave_date"))
        if leave is not None and leave.year < ctx.tax_year:
            out.append(Finding("YE-15", r, "leave_date", leave.isoformat(), None, None, [], {"kind": "leave"},
                               no_suggestion_reason="퇴사일이 귀속연도 이전입니다. 대상자 포함 여부를 확인하세요"))
    return out


REGISTRY = {
    "YE-01": ye01, "YE-02": ye02, "YE-03": ye03, "YE-04": ye04, "YE-05": ye05,
    "YE-06": ye06, "YE-07": ye07, "YE-08": ye08, "YE-09": ye09, "YE-10": ye10,
    "YE-11": ye11, "YE-12": ye12, "YE-13": ye13, "YE-14": ye14, "YE-15": ye15,
}
