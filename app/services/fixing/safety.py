"""자동 수정 안전 조건(FR-F5). 하나라도 해당하면 자동 수정에서 제외하고 확인 대기로 둔다."""
from datetime import datetime, timedelta

from app.db import now_dt

REASON_LABEL = {
    "eligibility": "공제 요건 판단",
    "not_auto_rule": "자동 수정 불가 룰",
    "not_in_scope": "자동 수정 범위 밖 룰",
    "no_suggestion": "제안 값 없음",
    "high_amount": "고액(영향 금액 임계치 초과)",
    "no_amount": "영향 금액 산정 불가",
    "low_confidence": "저신뢰도",
    "sample_param": "샘플값 기준 사용",
    "personal": "인적사항 변경",
    "recent_rule": "최근 반영된 기준 사용",
}


def ruleset_context(conn, version_id, meta):
    """룰별 최근 변경 시각(파라미터 changed_at 중 최댓값)."""
    changed = {}
    for (rid, _k), m in meta.items():
        if m["changed_at"]:
            changed[rid] = max(changed.get(rid, ""), m["changed_at"])
    return {"changed_at": changed, "version_id": version_id}


def _recent(changed_at, days, now=None):
    if not changed_at:
        return False
    try:
        t = datetime.strptime(changed_at, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return (now or now_dt()) - t < timedelta(days=int(days))


def exclusion_reasons(f: dict, settings: dict, rctx: dict, now=None) -> list:
    reasons = []
    if f["is_eligibility"]:
        reasons.append("eligibility")
    if not f["auto_fixable"]:
        reasons.append("not_auto_rule")
    elif f["rule_id"] not in (settings.get("auto_fix_rules") or []):
        reasons.append("not_in_scope")
    if f.get("suggested") is None:
        reasons.append("no_suggestion")
    if f.get("impact") is None:
        reasons.append("no_amount")
    elif f["impact"] > float(settings.get("auto_fix_amount_threshold") or 0):
        reasons.append("high_amount")
    if f["score"] < float(settings.get("auto_fix_min_confidence") or 0.9):
        reasons.append("low_confidence")
    if f.get("is_sample"):
        reasons.append("sample_param")
    if f.get("personal"):
        reasons.append("personal")
    used = {f["rule_id"]} | {ref[0] for ref in f.get("param_refs", [])}
    days = settings.get("recent_rule_protect_days") or 0
    if any(_recent(rctx["changed_at"].get(r), days, now) for r in used):
        reasons.append("recent_rule")
    return reasons


def labels(reasons):
    return [REASON_LABEL.get(r, r) for r in reasons]
