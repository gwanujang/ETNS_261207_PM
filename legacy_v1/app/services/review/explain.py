"""오류 설명·질문 문구. 기본은 템플릿, LLM은 설명 문구 다듬기 보조(판정·값에 영향 없음)."""
from app.services import llm
from app.services.privacy import mask_text

TYPE_LABEL = {"CALC": "계산 정합성", "RULE": "기준 적용 정합성", "INPUT": "입력값 점검", "ANOMALY": "이상치"}
CONF_LABEL = {"high": "높음", "medium": "중간", "low": "낮음"}
STATUS_LABEL = {"pending": "대기", "approved": "승인", "skipped": "건너뜀", "fixed": "수정됨"}


def question(f: dict) -> str:
    basis = f" (룰 {f['rule_id']} v{f['rule_version']})" if f.get("rule_id") else ""
    if f.get("suggested_value") is None:
        return f"{f['description']}{basis} 확인이 필요합니다."
    return f"{f['description']}{basis} 제안 값({mask_text(f['suggested_value'])})으로 수정할까요?"


def explanation(f: dict, llm_enabled: bool) -> str:
    base = question(f)
    if not llm.available(llm_enabled):
        return base
    # LLM에는 위치·유형·룰 정보만 보낸다(현재 값/개인정보 미전송)
    prompt = ("다음 연말정산 검수 오류를 담당자가 이해하기 쉽게 한두 문장으로 설명하세요. 숫자나 판정을 바꾸지 마세요.\n"
              f"유형: {TYPE_LABEL.get(f['check_type'])}\n설명: {f['description']}\n근거 룰: {f.get('rule_id') or '-'}")
    text = llm.complete(prompt, llm_enabled, max_tokens=300)
    return text or base
