"""시드 검수 룰 YE-01~YE-20.

모든 수치는 ctx.params(기준 DB 파라미터)에서만 읽는다. 순수 함수: 난수·현재 시각·네트워크·LLM 의존 없음.
"""
import math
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


# ── 세액 계산(YE-11·12·16~20) ───────────────────────────────
def bracket(x, table):
    """구간표 적용: x가 속한 구간(over 초과, 첫 구간은 0부터)의 base + rate × (x − over), floor가 있으면 그 이상. 원 미만 절사."""
    if x is None or not table:
        return None
    pick = table[0]
    for b in table:
        if x > b["over"]:
            pick = b
    v = pick["base"] + pick["rate"] * (x - pick["over"])
    if pick.get("floor") is not None:
        v = max(v, pick["floor"])
    return int(math.floor(v + 1e-6))


PERSONAL_REFS = [("YE-17", "basic_amount"), ("YE-17", "additional_amounts")]
EARNED_REFS = [("YE-16", "earned_ded_brackets"), ("YE-16", "earned_ded_cap")]
RATE_REFS = [("YE-18", "tax_rate_brackets")]
ECREDIT_REFS = [("YE-19", "earned_credit_brackets"), ("YE-19", "earned_credit_limits")]
CHILD_REFS = [("YE-20", "child_credit_amounts"), ("YE-20", "child_credit_extra"), ("YE-20", "child_min_age"),
              ("YE-20", "child_relations")]
ADD_KEYS = ("senior", "disabled", "woman", "single_parent")


def _personal(ctx, deps):
    """부양가족 시트 → (인적공제 합계, 기본공제 인원, 추가공제 합계). 본인 행이 없으면 본인 1명을 더한다."""
    basic, add = ctx.p("YE-17", "basic_amount"), ctx.p("YE-17", "additional_amounts") or {}
    if basic is None:
        return None
    n, extra = 0, 0
    if not any(d.text("relation") == "0" for d in deps):
        n += 1
    for d in deps:
        if not d.flag("basic"):
            continue
        n += 1
        for k in ADD_KEYS:
            if k == "woman" and d.flag("single_parent"):
                continue  # 부녀자·한부모 동시 적용 시 한부모만(YE-07)
            if d.flag(k):
                extra += add.get(k, 0)
    return int(n * basic + extra), n, int(extra)


def _child_credit(ctx, deps):
    """기본공제 대상 자녀 중 기준 연령 이상 인원 → (자녀세액공제, 인원, 연령 확인 불가 인원)."""
    amts, extra = ctx.p("YE-20", "child_credit_amounts"), ctx.p("YE-20", "child_credit_extra")
    min_age, rels = ctx.p("YE-20", "child_min_age"), ctx.p("YE-20", "child_relations")
    if not amts or min_age is None or not rels:
        return None
    n, unknown = 0, 0
    for d in deps:
        if not d.flag("basic") or d.text("relation") not in rels:
            continue
        age = age_in(d.text("rrn"), ctx.tax_year)
        if age is None:
            unknown += 1
        elif age >= min_age:
            n += 1
    if n == 0:
        return 0, 0, unknown
    if str(n) in amts:
        return int(amts[str(n)]), n, unknown
    top = max(int(k) for k in amts)
    return int(amts[str(top)] + (extra or 0) * (n - top)), n, unknown


def _uniq(refs):
    out = []
    for k in refs:
        if k not in out:
            out.append(k)
    return out


def _settle_one(ctx, r, deps):
    """정산결과 한 행을 법정 산식으로 다시 계산한다.

    → ({열: (기대값, 근거 파라미터)}, 부가 정보). 상위 값(근로소득공제·인적공제·산출세액 …)이 파일과 다르면 바로잡은 값을
    이어서 써서, 부양가족 한 명을 고치면 인적공제 → 소득공제합계 → 과세표준 → 산출세액 → 결정세액 → 차감징수세액이
    한 번에 다시 계산된다. 근거 파라미터는 바로잡은 상위 값이 실제로 영향을 준 경우에만 이어 붙인다
    (샘플 기준이 섞이면 자동 수정에서 빠지도록).
    """
    emp, gross = r.text("emp_no"), r.num("gross")
    c, info = {}, {}

    def eff(col):
        """다음 단계에 넘길 값. 법정 산식(YE-16~20)으로 바로잡힌 값은 이어서 쓰고, 합계·산식 자체의 불일치(YE-11·12)는
        그 칸만 지적한다(결정세액은 예외: 바로잡은 결정세액으로 차감징수세액을 본다)."""
        cur = r.num(col)
        if col not in c or c[col][0] is None:
            return cur, []
        v, refs = c[col]
        if cur is None:
            return v, refs
        if abs(cur - v) <= 1:
            return v, []
        if refs or col == "decided_tax":
            return v, refs
        return cur, []

    br, cap = ctx.p("YE-16", "earned_ded_brackets"), ctx.p("YE-16", "earned_ded_cap")
    if gross is not None and br:
        v = bracket(gross, br)
        c["earned_deduction"] = (min(v, cap) if cap is not None else v, EARNED_REFS)
    if deps:
        got = _personal(ctx, deps)
        if got:
            c["personal_total"] = (got[0], PERSONAL_REFS)
            info["basic_n"], info["additional"] = got[1], got[2]
    (e, er), (pv, pr) = eff("earned_deduction"), eff("personal_total")
    inc_items, info["missing_income"] = _sum_by(ctx, emp, "income")
    if e is not None and pv is not None:
        c["income_ded_total"] = (int(e + pv + inc_items), _uniq(er + pr))
    d, dr = eff("income_ded_total")
    if gross is not None and d is not None:
        c["tax_base"] = (max(0, int(gross - d)), dr)
    tb, tr = eff("tax_base")
    rates = ctx.p("YE-18", "tax_rate_brackets")
    if tb is not None and rates:
        c["calc_tax"] = (bracket(tb, rates), _uniq(tr + RATE_REFS))
    ct, cr = eff("calc_tax")
    cb, lim = ctx.p("YE-19", "earned_credit_brackets"), ctx.p("YE-19", "earned_credit_limits")
    if ct is not None and gross is not None and cb and lim:
        credit, limit = bracket(ct, cb), bracket(gross, lim)
        c["earned_credit"] = (min(credit, limit), _uniq(cr + ECREDIT_REFS))
        info["ec_credit"], info["ec_limit"] = credit, limit
    if deps:
        got = _child_credit(ctx, deps)
        if got:
            c["child_credit"] = (got[0], CHILD_REFS)
            info["children"], info["child_unknown"] = got[1], got[2]
    credit_items, info["missing_credit"] = _sum_by(ctx, emp, "credit")
    total, refs = credit_items, []
    for col in ("earned_credit", "child_credit"):
        if r.num(col) is not None:  # 파일에 그 열 값이 있을 때만 합계에 넣는다(구 양식 호환)
            v, rr = eff(col)
            total += v
            refs += rr
    c["credit_total"] = (int(total), _uniq(refs))
    ct, cr = eff("calc_tax")
    cd, cdr = eff("credit_total")
    if ct is not None and cd is not None:
        c["decided_tax"] = (max(0, int(ct - cd)), _uniq(cr + cdr))
    dt, dtr = eff("decided_tax")
    pp = r.num("prepaid_tax")
    if dt is not None and pp is not None:
        c["settle_tax"] = (int(dt - pp), dtr)
    return c, info


def _settlements(ctx):
    cache = getattr(ctx, "_settle_cache", None)
    if cache is None:
        deps = ctx.doc.by_emp("dependents")
        cache = [(r, *_settle_one(ctx, r, deps.get(r.text("emp_no"), []))) for r in ctx.doc.rows("results")]
        ctx._settle_cache = cache
    return cache


def _diff(r, c, col):
    """→ (파일 값, 기대값, 근거) 또는 None(값 없음·일치)"""
    if col not in c or c[col][0] is None:
        return None
    cur = r.num(col)
    exp, refs = c[col]
    if cur is None or abs(cur - exp) <= 1:
        return None
    return cur, int(exp), refs


def ye11(ctx):
    out = []
    for r, c, info in _settlements(ctx):
        got = _diff(r, c, "credit_total")
        if got:
            cur, exp, refs = got
            out.append(Finding("YE-11", r, "credit_total", cur, exp, int(abs(cur - exp)), refs,
                               {"kind": "credit", "chained": 1 if refs else 0}, missing=info["missing_credit"]))
        got = _diff(r, c, "income_ded_total")
        if got:
            cur, exp, refs = got
            out.append(Finding("YE-11", r, "income_ded_total", cur, exp, None, refs,
                               {"kind": "income", "chained": 1 if refs else 0}, missing=info["missing_income"]))
    return out


def ye12(ctx):
    out = []
    for r, c, _ in _settlements(ctx):
        for col, kind, money in (("tax_base", "tax_base", False), ("decided_tax", "decided", True),
                                 ("settle_tax", "settle", True)):
            got = _diff(r, c, col)
            if got:
                cur, exp, refs = got
                out.append(Finding("YE-12", r, col, cur, exp, int(abs(cur - exp)) if money else None, refs,
                                   {"kind": kind, "chained": 1 if refs else 0}))
    return out


def ye16(ctx):
    out = []
    for r, c, _ in _settlements(ctx):
        got = _diff(r, c, "earned_deduction")
        if got:
            cur, exp, refs = got
            out.append(Finding("YE-16", r, "earned_deduction", cur, exp, None, refs, {"gross": r.num("gross")},
                               related=[r.cell("gross")]))
    return out


def ye17(ctx):
    out = []
    for r, c, info in _settlements(ctx):
        got = _diff(r, c, "personal_total")
        if got:
            cur, exp, refs = got
            out.append(Finding("YE-17", r, "personal_total", cur, exp, None, refs,
                               {"basic_n": info.get("basic_n"), "additional": info.get("additional")}))
    return out


def ye18(ctx):
    out = []
    for r, c, _ in _settlements(ctx):
        got = _diff(r, c, "calc_tax")
        if got:
            cur, exp, refs = got
            tb = c["tax_base"][0] if "tax_base" in c else r.num("tax_base")
            out.append(Finding("YE-18", r, "calc_tax", cur, exp, int(abs(cur - exp)), refs,
                               {"tax_base": tb, "chained": 1 if len(refs) > len(RATE_REFS) else 0},
                               related=[r.cell("tax_base")]))
    return out


def ye19(ctx):
    out = []
    for r, c, info in _settlements(ctx):
        got = _diff(r, c, "earned_credit")
        if got:
            cur, exp, refs = got
            out.append(Finding("YE-19", r, "earned_credit", cur, exp, int(abs(cur - exp)), refs,
                               {"credit": info.get("ec_credit"), "limit": info.get("ec_limit"),
                                "chained": 1 if len(refs) > len(ECREDIT_REFS) else 0},
                               related=[r.cell("calc_tax"), r.cell("gross")]))
    return out


def ye20(ctx):
    out = []
    for r, c, info in _settlements(ctx):
        got = _diff(r, c, "child_credit")
        if got:
            cur, exp, refs = got
            out.append(Finding("YE-20", r, "child_credit", cur, exp, int(abs(cur - exp)), refs,
                               {"children": info.get("children")}, missing=info.get("child_unknown", 0)))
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
    "YE-16": ye16, "YE-17": ye17, "YE-18": ye18, "YE-19": ye19, "YE-20": ye20,
}
