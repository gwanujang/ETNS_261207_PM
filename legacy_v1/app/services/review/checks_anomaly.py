"""이상치(ANOMALY): 전년 대비 급변, 타 직원 대비 편차. 수정안 없이 확인만 요청한다(신뢰도 낮음)."""
import statistics

from app.services.review.common import Ctx, num, won


def run(ctx: Ctx):
    ratio_thr = float(ctx.settings.get("anomaly_yoy_ratio", 0.5))
    z_thr = float(ctx.settings.get("anomaly_z", 3.0))
    prior = {str(r.get("emp_no")): r for r in ctx.sheet("prior")}
    sname = ctx.sheet_name("results")
    rates = []
    for row in ctx.sheet("results"):
        cur, gross = num(row.get("final_tax")), num(row.get("gross"))
        p = prior.get(str(row.get("emp_no")))
        if cur is not None and p is not None:
            pv = num(p.get("final_tax"))
            if pv is not None and pv > 0:
                change = (cur - pv) / pv
                if abs(change) > ratio_thr:
                    ctx.add("ANOMALY", "results", row, "final_tax", "ANOMALY_YOY",
                            f"{sname} 시트 {ctx.cell('results', 'final_tax', row)}의 결정세액({won(cur)})이 전년({won(pv)}) 대비 "
                            f"{float(change) * 100:+.0f}% 변동했습니다. 입력 누락·오류 여부를 확인하세요.",
                            None, cur, None, None, "low")
        if cur is not None and gross is not None and gross > 0:
            rates.append((row, float(cur / gross)))
    if len(rates) >= 5:
        vals = [r for _, r in rates]
        mean, sd = statistics.fmean(vals), statistics.pstdev(vals)
        if sd > 0:
            for row, r in rates:
                z = (r - mean) / sd
                if abs(z) > z_thr:
                    ctx.add("ANOMALY", "results", row, "final_tax", "ANOMALY_PEER",
                            f"{sname} 시트 {ctx.cell('results', 'final_tax', row)}: 총급여 대비 결정세액 비율({r * 100:.2f}%)이 "
                            f"타 직원 평균({mean * 100:.2f}%)과 크게 다릅니다(z={z:+.1f}).",
                            None, row.get("final_tax"), None, None, "low")
