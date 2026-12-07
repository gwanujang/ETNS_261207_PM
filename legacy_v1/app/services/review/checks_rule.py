"""기준 적용 정합성(RULE): 해당 귀속연도의 현재 룰 버전·공제율 적용 여부."""
from decimal import Decimal

from app.services.review.common import Ctx, floor_won, is_num, num


def run(ctx: Ctx):
    if not ctx.rules:
        rows = ctx.sheet("employees")[:1] or [{"_row": 2}]
        ctx.add("RULE", "employees", rows[0], "tax_year", "RULE_NO_RULES",
                f"{ctx.tax_year}년 귀속에 적용할 활성 룰이 기준 DB에 없습니다.", None, ctx.tax_year, None, None, "high")
        return
    for row in ctx.sheet("employees"):
        ty = row.get("tax_year")
        if ty is not None and is_num(ty) and int(ty) != ctx.tax_year:
            ctx.add("RULE", "employees", row, "tax_year", "RULE_YEAR",
                    f"{ctx.sheet_name('employees')} 시트 {ctx.cell('employees', 'tax_year', row)}의 귀속연도({int(ty)})가 "
                    f"검수 귀속연도({ctx.tax_year})와 다릅니다.", None, ty, None, None, "medium")
    sname = ctx.sheet_name("deductions")
    for row in ctx.sheet("deductions"):
        code = str(row.get("code") or "")
        if not code:
            continue
        rule = ctx.rules.get(code)
        if not rule:
            ctx.add("RULE", "deductions", row, "code", "RULE_MISSING",
                    f"{sname} 시트 {ctx.cell('deductions', 'code', row)}의 항목코드 {code}에 해당하는 "
                    f"{ctx.tax_year}년 귀속 활성 룰이 없습니다.", None, code, None, None, "medium")
            continue
        ver = row.get("rule_version")
        if ver is not None:
            try:
                v = int(str(ver).lstrip("vV"))
            except ValueError:
                v = None
            if v != rule["version"]:
                ctx.add("RULE", "deductions", row, "rule_version", "RULE_VERSION",
                        f"{sname} 시트 {ctx.cell('deductions', 'rule_version', row)}의 적용 룰 버전(v{ver})이 "
                        f"{code} 현재 버전(v{rule['version']})과 다릅니다.", rule, ver, rule["version"], 0, "high")
        f = rule["formula"]
        rate = row.get("rate")
        if f.get("type") == "rate_limit" and f.get("rate") is not None and rate is not None and is_num(rate):
            if abs(float(rate) - float(f["rate"])) > 1e-9:
                spend = num(row.get("spend"))
                impact = None
                if spend is not None:
                    a = floor_won(spend * Decimal(str(rate)))
                    b = floor_won(spend * Decimal(str(f["rate"])))
                    if f.get("cap") is not None:
                        a, b = min(a, int(f["cap"])), min(b, int(f["cap"]))
                    impact = abs(a - b)
                ctx.add("RULE", "deductions", row, "rate", "RULE_RATE",
                        f"{sname} 시트 {ctx.cell('deductions', 'rate', row)}의 공제율({rate})이 "
                        f"{code} v{rule['version']} 공제율({f['rate']})과 다릅니다.", rule, rate, f["rate"], impact, "high")
