"""자동 수정 안전 조건: 아래 중 하나라도 해당하면 자동 모드에서도 반드시 확인을 거친다."""
from datetime import date, datetime

CONFIRM_REASON = {
    "no_suggestion": "제안 값 없음(확인만 필요)",
    "scope": "자동 수정 적용 범위 밖의 오류 유형",
    "threshold": "영향 금액이 임계치 초과",
    "impact_unknown": "영향 금액 산정 불가",
    "low_confidence": "신뢰도 낮음",
    "interpretation": "법령 해석 필요 룰",
    "sample_rule": "샘플값(검증 필요) 룰 적용",
    "personal": "인적사항 변경",
    "recent_rule": "최근 변경·검증 이력이 짧은 룰",
    "no_rule": "근거 룰 없음",
}


def _days_since(ts: str, today: date):
    if not ts:
        return None
    try:
        return (today - datetime.strptime(ts[:10], "%Y-%m-%d").date()).days
    except ValueError:
        return None


def evaluate(finding: dict, rule: dict, settings: dict, personal_fields: list, today: date = None) -> list:
    """확인이 필요한 사유 코드 목록(빈 목록이면 자동 수정 가능)."""
    today = today or date.today()
    reasons = []
    if finding.get("suggested_value") is None:
        return ["no_suggestion"]
    if finding["check_type"] not in settings.get("auto_scope", []):
        reasons.append("scope")
    impact = finding.get("impact_amount")
    if impact is None:
        reasons.append("impact_unknown")
    elif impact > settings.get("amount_threshold", 0):
        reasons.append("threshold")
    if finding.get("confidence") == "low":
        reasons.append("low_confidence")
    if finding.get("field") in personal_fields or finding.get("sheet_key") == "employees":
        reasons.append("personal")
    if not rule:
        reasons.append("no_rule")
    else:
        if rule.get("needs_interpretation"):
            reasons.append("interpretation")
        if rule.get("is_sample"):
            reasons.append("sample_rule")
        days = _days_since(rule.get("verified_at"), today)
        if days is None or days < settings.get("recent_rule_days", 30):
            reasons.append("recent_rule")
    return reasons


def labels(codes) -> list:
    return [CONFIRM_REASON.get(c, c) for c in codes or []]
