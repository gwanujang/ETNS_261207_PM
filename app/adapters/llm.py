"""LLM 어댑터(선택). 설명 문구와 룰 변경안 '초안' 작성에만 쓴다.

- 공식 anthropic SDK를 쓰며, 패키지나 인증 정보가 없으면 NullLlmClient(항상 None)로 동작한다.
- 호출 실패·거부(refusal)·빈 응답은 모두 None → 호출부가 템플릿으로 대체한다.
- 개인정보 제거는 호출부(privacy.strip_pii)에서 끝낸 뒤 넘긴다.
"""
import logging
import os

log = logging.getLogger(__name__)


class LlmClient:
    def complete(self, system: str, prompt: str, max_tokens: int = 1024):
        raise NotImplementedError


class NullLlmClient(LlmClient):
    def complete(self, system, prompt, max_tokens=1024):
        return None


class ClaudeLlmClient(LlmClient):
    def __init__(self, model: str):
        import anthropic  # 선택 의존성
        self._anthropic = anthropic
        self.client = anthropic.Anthropic(timeout=30.0)
        self.model = model

    def complete(self, system, prompt, max_tokens=1024):
        a = self._anthropic
        try:
            resp = self.client.beta.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                system=system,
                output_config={"effort": "low"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                messages=[{"role": "user", "content": prompt}],
            )
        except a.AuthenticationError:
            log.warning("LLM 인증 실패 - 템플릿으로 대체")
            return None
        except a.RateLimitError:
            log.warning("LLM 요청 한도 초과 - 템플릿으로 대체")
            return None
        except a.APIStatusError as e:
            log.warning("LLM API 오류(%s) - 템플릿으로 대체", e.status_code)
            return None
        except a.APIConnectionError:
            log.warning("LLM 연결 실패 - 템플릿으로 대체")
            return None
        if resp.stop_reason == "refusal":
            return None
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        return text or None


def _has_credentials() -> bool:
    return any(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"))


def get_client(enabled: bool, model: str) -> LlmClient:
    if not enabled or not _has_credentials():
        return NullLlmClient()
    try:
        return ClaudeLlmClient(model)
    except Exception as e:  # 패키지 미설치 등
        log.warning("LLM 클라이언트 생성 실패(%s) - 템플릿으로 대체", e)
        return NullLlmClient()
