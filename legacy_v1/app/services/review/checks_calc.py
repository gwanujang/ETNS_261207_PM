"""계산 정합성(CALC): 공제율·산식, 한도, 합계."""
from decimal import Decimal

from app.services.review.common import Ctx, floor_won, num, won


def _item_expected(rule, spend: Decimal):
    f = rule["formula"]
    if f.get("rate") is None:
        return None, False
    raw = floor_won(spend * Decimal(str(f["rate"])))
    cap = f.get("cap")
    if cap is not None and raw > cap:
        return int(cap), True
    return raw, False


def check_deduction_items(ctx: Ctx):
    deps = {}
    for d in ctx.sheet("dependents"):
        if str(d.get("basic") or "").upper() == "Y":
            deps[str(d.get("emp_no"))] = deps.get(str(d.get("emp_no")), 0) + 1
    for row in ctx.sheet("deductions"):
        rule = ctx.rules.get(str(row.get("code") or ""))
        if not rule:
            continue  # 룰 없음은 RULE 검수에서 처리
        f = rule["formula"]
        amount = num(row.get("amount"))
        if amount is None:
            continue  # 형식 오류는 INPUT 검수에서 처리
        if f.get("type") == "rate_limit":
            spend = num(row.get("spend"))
            if spend is None:
                continue
            expected, capped = _item_expected(rule, spend)
            if expected is None or int(amount) == expected:
                continue
            if capped and amount > expected:
                ctx.add("CALC", "deductions", row, "amount", "CALC_LIMIT",
                        f"{ctx.sheet_name('deductions')} 시트 {ctx.cell('deductions', 'amount', row)}의 공제금액({won(amount)})이 "
                        f"한도({won(expected)})를 초과합니다.",
                        rule, amount, expected, abs(int(amount) - expected), "high")
            else:
                ctx.add("CALC", "deductions", row, "amount", "CALC_FORMULA",
                        f"{ctx.sheet_name('deductions')} 시트 {ctx.cell('deductions', 'amount', row)}의 공제금액({won(amount)})이 "
                        f"지출액×공제율 산식 결과({won(expected)})와 다릅니다.",
                        rule, amount, expected, abs(int(amount) - expected), "high")
        elif f.get("type") == "per_person":
            per = f.get("amount_per_person")
            if per is None:
                continue
            persons = 1 + deps.get(str(row.get("emp_no")), 0)
            expected = int(per) * persons
            if int(amount) != expected:
                ctx.add("CALC", "deductions", row, "amount", "CALC_PERSONAL",
                        f"{ctx.sheet_name('deductions')} 시트 {ctx.cell('deductions', 'amount', row)}의 인적공제({won(amount)})가 "
                        f"공제대상 {persons}명 기준 금액({won(expected)})과 다릅니다.",
                        rule, amount, expected, abs(int(amount) - expected), "high")


def _items_sum(ctx: Ctx, emp_rows, category):
    total = Decimal(0)
    for r in emp_rows:
        rule = ctx.rules.get(str(r.get("code") or ""))
        if rule and rule["formula"].get("category") == category:
            a = num(r.get("amount"))
            if a is not None:
                total += a
    return int(total)


def check_result_formulas(ctx: Ctx):
    by_emp = ctx.deductions_by_emp()
    formulas = [r for r in sorted(ctx.rules.values(), key=lambda x: x["rule_id"])
                if r["formula"].get("sheet") == "results" and r["formula"].get("type") in ("bracket", "sum", "diff")]
    sname = ctx.sheet_name("results")
    for row in ctx.sheet("results"):
        emp = str(row.get("emp_no"))
        for rule in formulas:
            f = rule["formula"]
            target = f["target"]
            cur = num(row.get(target))
            if cur is None:
                continue
            expected = None
            label = ""
            if f["type"] == "bracket":
                base = num(row.get(f["base"]))
                if base is None or any(b.get("rate") is None or b.get("over") is None for b in f["brackets"]):
                    continue
                br = [b for b in sorted(f["brackets"], key=lambda b: b["over"]) if base > b["over"]]
                if not br:
                    expected = 0
                else:
                    b = br[-1]
                    expected = floor_won(Decimal(str(b.get("base_amount") or 0)) + (base - Decimal(str(b["over"]))) * Decimal(str(b["rate"])))
                if f.get("cap") is not None:
                    expected = min(expected, int(f["cap"]))
                label = "구간 산식 결과"
            elif f["type"] == "sum":
                total, ok = 0, True
                for c in f["components"]:
                    if "col" in c:
                        v = num(row.get(c["col"]))
                        if v is None:
                            ok = False
                            break
                        total += int(v)
                    else:
                        total += _items_sum(ctx, by_emp.get(emp, []), c["items_category"])
                if not ok:
                    continue
                expected = total
                label = "항목 합산"
            elif f["type"] == "diff":
                a, b = num(row.get(f["minuend"])), num(row.get(f["subtrahend"]))
                if a is None or b is None:
                    continue
                expected = int(a - b)
                if f.get("floor") is not None:
                    expected = max(expected, int(f["floor"]))
                label = "산식(차감) 결과"
            if expected is not None and int(cur) != expected:
                cell = ctx.cell("results", target, row)
                colname = ctx.template["sheets"][sname]["columns"][target]
                ctx.add("CALC", "results", row, target, "CALC_SUM" if f["type"] == "sum" else "CALC_FORMULA",
                        f"{sname} 시트 {cell}의 {colname}({won(cur)})가 {label}({won(expected)})과 다릅니다.",
                        rule, cur, expected, abs(int(cur) - expected), "high")


def run(ctx: Ctx):
    check_deduction_items(ctx)
    check_result_formulas(ctx)
