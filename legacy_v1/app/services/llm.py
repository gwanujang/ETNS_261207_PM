"""선택적 LLM 보조(요약·영향 룰 추천·오류 설명 문구).

- 설정에서 'LLM 사용'을 켜고 anthropic 패키지·자격 증명이 있을 때만 동작한다.
- 판정·계산·값 반영에는 절대 쓰지 않는다. 실패하면 None을 돌려주고 호출부가 규칙 기반으로 대체한다.
- 호출 전 반드시 privacy.strip_pii로 개인정보를 제거한다(이 모듈에서도 한 번 더 제거).
"""
import logging
import os

from app.services.privacy import strip_pii

log = logging.getLogger(__name__)
MODEL = os.environ.get("LLM_MODEL", "claude-opus-5-5")


def available(enabled: bool) -> bool:
    if not enabled:
        return False
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return True


def complete(prompt: str, enabled: bool, system: str = "", max_tokens: int = 1024):
    """짧은 텍스트 생성. 사용 불가·오류·거절 시 None."""
    if not available(enabled):
        return None
    try:
        import anthropic
        client = anthropic.Anthropic()
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=max_tokens,
            system=system or "당신은 한국 연말정산 실무 보조자입니다. 간결한 한국어로 답합니다.",
            output_config={"effort": "low"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": strip_pii(prompt)}],
        )
        if resp.stop_reason == "refusal":
            return None
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text").strip()
        return text or None
    except Exception as e:  # LLM 실패는 기능에 영향 주지 않는다
        log.warning("LLM 호출 실패: %s", e)
        return None
