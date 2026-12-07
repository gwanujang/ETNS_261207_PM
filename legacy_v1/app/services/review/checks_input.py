"""입력값 점검(INPUT): 누락, 형식 오류, 중복 공제, 부양가족 요건."""
from app.services.review.common import RRN_FORMAT, Ctx, compare, find_rule, is_num, num, won

NUMERIC = {"deductions": ["spend", "amount"], "dependents": ["age", "income"]}


def _missing_and_format(ctx: Ctx):
    for sname, spec in ctx.template["sheets"].items():
        key = spec["key"]
        numeric = set(spec.get("numeric", [])) | set(NUMERIC.get(key, []))
        for row in ctx.sheet(key):
            for fld in spec.get("required", []):
                if row.get(fld) is None and fld in ctx.data["columns"].get(key, {}):
                    ctx.add("INPUT", key, row, fld, "INPUT_MISSING",
                            f"{sname} 시트 {ctx.cell(key, fld, row)}의 필수값 '{spec['columns'][fld]}'이(가) 비어 있습니다.",
                            None, None, None, None, "high")
            for fld in numeric:
                v = row.get(fld)
                if v is not None and not is_num(v):
                    ctx.add("INPUT", key, row, fld, "INPUT_FORMAT",
                            f"{sname} 시트 {ctx.cell(key, fld, row)}의 '{spec['columns'][fld]}' 값이 숫자가 아닙니다.",
                            None, v, None, None, "high")
            if "rrn" in spec["columns"]:
                v = row.get("rrn")
                if v is not None and not RRN_FORMAT.match(str(v)):
                    ctx.add("INPUT", key, row, "rrn", "INPUT_FORMAT",
                            f"{sname} 시트 {ctx.cell(key, 'rrn', row)}의 주민등록번호 형식(######-#######)이 올바르지 않습니다.",
                            None, v, None, None, "high")


def _unknown_employee(ctx: Ctx):
    emps = ctx.employees()
    for key in ("dependents", "deductions", "results"):
        for row in ctx.sheet(key):
            e = row.get("emp_no")
            if e is not None and str(e) not in emps:
                ctx.add("INPUT", key, row, "emp_no", "INPUT_UNKNOWN_EMP",
                        f"{ctx.sheet_name(key)} 시트 {ctx.cell(key, 'emp_no', row)}의 사번 {e}이(가) 직원정보에 없습니다.",
                        None, e, None, None, "high")


def _duplicates(ctx: Ctx):
    seen = {}
    for row in ctx.sheet("deductions"):
        k = (str(row.get("emp_no")), str(row.get("code")), row.get("spend"))
        if row.get("spend") is None:
            continue
        if k in seen:
            amount = num(row.get("amount"))
            ctx.add("INPUT", "deductions", row, "amount", "INPUT_DUP",
                    f"{ctx.sheet_name('deductions')} 시트 {ctx.cell('deductions', 'amount', row)}: 같은 사번·항목·지출액이 "
                    f"{seen[k]}행과 중복되어 이중 공제로 보입니다.",
                    ctx.rules.get(str(row.get("code"))), amount, 0 if amount is not None else None,
                    int(amount) if amount is not None else None, "medium")
        else:
            seen[k] = row["_row"]
    claimed = {}
    for row in ctx.sheet("dependents"):
        if str(row.get("basic") or "").upper() != "Y" or not row.get("rrn"):
            continue
        k = str(row["rrn"])
        if k in claimed and claimed[k][0] != str(row.get("emp_no")):
            ctx.add("INPUT", "dependents", row, "basic", "INPUT_DUP_DEPENDENT",
                    f"{ctx.sheet_name('dependents')} 시트 {ctx.cell('dependents', 'basic', row)}: 같은 부양가족이 "
                    f"{claimed[k][1]}행(다른 직원)에서도 기본공제되어 중복 공제로 보입니다.",
                    None, row.get("basic"), None, None, "medium")
        else:
            claimed.setdefault(k, (str(row.get("emp_no")), row["_row"]))


def _dependent_requirements(ctx: Ctx):
    per_rule = find_rule(ctx, "per_person")
    per_amount = per_rule["formula"].get("amount_per_person") if per_rule else None
    elig = [r for r in sorted(ctx.rules.values(), key=lambda x: x["rule_id"])
            if r["formula"].get("type") in ("eligibility", "age_eligibility")]
    sname = ctx.sheet_name("dependents")
    for row in ctx.sheet("dependents"):
        if str(row.get("basic") or "").upper() != "Y":
            continue
        for rule in elig:
            f = rule["formula"]
            if f["type"] == "eligibility":
                v = num(row.get(f["field"]))
                if v is None or f.get("value") is None:
                    continue
                if not compare(f["op"], v, f["value"]):
                    ctx.add("INPUT", "dependents", row, "basic", "INPUT_DEPENDENT",
                            f"{sname} 시트 {ctx.cell('dependents', 'basic', row)}: 부양가족 연소득({won(v)})이 "
                            f"{rule['item_name']}({f['op']} {won(f['value'])})을 충족하지 않는데 기본공제(Y)로 되어 있습니다.",
                            rule, row.get("basic"), "N", per_amount, "medium")
                    break
            else:
                cond = f["by_relation"].get(str(row.get("relation") or ""))
                v = num(row.get(f.get("field", "age")))
                if not cond or v is None or cond.get("value") is None:
                    continue
                if not compare(cond["op"], v, cond["value"]):
                    ctx.add("INPUT", "dependents", row, "basic", "INPUT_DEPENDENT",
                            f"{sname} 시트 {ctx.cell('dependents', 'basic', row)}: {row.get('relation')} 연령({int(v)}세)이 "
                            f"{rule['item_name']}({cond['op']} {cond['value']}세)을 충족하지 않는데 기본공제(Y)로 되어 있습니다.",
                            rule, row.get("basic"), "N", per_amount, "medium")
                    break


def run(ctx: Ctx):
    _missing_and_format(ctx)
    _unknown_employee(ctx)
    _duplicates(ctx)
    _dependent_requirements(ctx)
