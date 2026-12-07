"""5단계 판정(규칙 기반, 결정적).

감지(detected) → 후보(candidate) → 의결(resolved) → 확정(confirmed) → 시행(effective)

핵심 규칙:
- '확정'은 공식 출처(official, 등급 A/B)에서 공포일·시행일·적용 귀속연도 3가지가 모두 확인될 때만.
- 뉴스(보조 출처)는 어떤 문구가 있어도 최대 '후보'.
- 확정 + 시행일 ≤ 오늘 → '시행'.
LLM 결과는 판정에 쓰지 않는다.
"""
import re
from datetime import date

STAGES = ["detected", "candidate", "resolved", "confirmed", "effective"]
STAGE_LABEL = {"detected": "감지", "candidate": "후보", "resolved": "의결", "confirmed": "확정", "effective": "시행"}

DATE = r"(\d{4})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})"
PROMUL_RE = re.compile(r"(?:공포일|공포|고시일|고시)\s*[:：]?\s*" + DATE)
EFFECT_RE = re.compile(r"(?:시행일|시행)\s*[:：]?\s*" + DATE)
YEAR_RE = re.compile(r"(?:적용\s*귀속연도|귀속연도)\s*[:：]?\s*(\d{4})|(\d{4})\s*년\s*귀속")

RESOLVED_KW = ["의결", "국회 통과", "본회의 통과", "국무회의", "가결"]
CANDIDATE_KW = ["개정안", "입법예고", "발표", "추진", "개편안", "정부안", "세법개정"]
DETECT_KW = ["개정", "개편", "인상", "인하", "상향", "하향", "공제", "세액", "연말정산", "한도"]


def _date(m):
    y, mo, d = (int(x) for x in m.groups()[:3])
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def extract_facts(text: str) -> dict:
    text = text or ""
    out = {"promulgation_date": None, "effective_date": None, "tax_year": None}
    m = PROMUL_RE.search(text)
    if m:
        out["promulgation_date"] = _date(m)
    m = EFFECT_RE.search(text)
    if m:
        out["effective_date"] = _date(m)
    m = YEAR_RE.search(text)
    if m:
        out["tax_year"] = int(m.group(1) or m.group(2))
    return out


def is_official(source: dict) -> bool:
    return source.get("category") == "official" and source.get("trust_grade") in ("A", "B")


def classify(item: dict, source: dict, today: date = None) -> tuple:
    """(stage, reason, facts) 반환. item: title, content, (선택) promulgation_date/effective_date/tax_year."""
    today = today or date.today()
    text = f"{item.get('title', '')} {item.get('content', '')}"
    facts = extract_facts(text)
    for k in ("promulgation_date", "effective_date", "tax_year"):
        if item.get(k):
            facts[k] = int(item[k]) if k == "tax_year" else str(item[k])[:10]

    official = is_official(source)
    missing = [lbl for k, lbl in (("promulgation_date", "공포일"), ("effective_date", "시행일"), ("tax_year", "적용 귀속연도"))
               if not facts.get(k)]
    has = lambda kws: any(k in text for k in kws)

    if official and not missing:
        if facts["effective_date"] <= today.isoformat():
            return "effective", "공식 출처·공포일·시행일·귀속연도 확인, 시행일 도래", facts
        return "confirmed", "공식 출처에서 공포일·시행일·귀속연도 모두 확인", facts

    if official:
        if has(RESOLVED_KW):
            return "resolved", f"공식 출처 의결 문구 확인, 확정 요건 누락: {', '.join(missing)}", facts
        if has(CANDIDATE_KW) or has(DETECT_KW):
            stage = "candidate" if has(CANDIDATE_KW) or facts.get("promulgation_date") else "detected"
            return stage, f"공식 출처, 확정 요건 누락: {', '.join(missing)}", facts
        return "detected", f"공식 출처, 구체 정보 부족(누락: {', '.join(missing)})", facts

    # 보조 출처(뉴스): 최대 '후보'
    if has(RESOLVED_KW) or has(CANDIDATE_KW) or (facts.get("effective_date") and has(DETECT_KW)):
        return "candidate", "보조 출처(뉴스)는 최대 '후보'까지만 판정(공식 출처 확인 필요)", facts
    return "detected", "보조 출처(뉴스) 키워드 감지", facts


def advance_effective(stage: str, effective_date: str, today: date = None) -> bool:
    today = today or date.today()
    return stage == "confirmed" and bool(effective_date) and effective_date <= today.isoformat()
