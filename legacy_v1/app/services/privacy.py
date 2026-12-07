"""개인정보 마스킹(화면·리포트·로그)과 LLM 전송 전 제거."""
import re

RRN_RE = re.compile(r"(?<!\d)(\d{6})[-\s]?([1-8])\d{6}(?!\d)")
PHONE_RE = re.compile(r"(?<!\d)01[016789][-\s]?\d{3,4}[-\s]?\d{4}(?!\d)")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
EMPNO_RE = re.compile(r"\bE\d{3,}\b")


def mask_rrn(text) -> str:
    if text is None:
        return ""
    return RRN_RE.sub(lambda m: f"{m.group(1)}-{m.group(2)}******", str(text))


def mask_text(text) -> str:
    """화면·리포트·로그용 마스킹."""
    if text is None:
        return ""
    s = mask_rrn(text)
    s = PHONE_RE.sub("010-****-****", s)
    return s


def mask_obj(obj):
    if isinstance(obj, dict):
        return {k: mask_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [mask_obj(v) for v in obj]
    if isinstance(obj, str):
        return mask_text(obj)
    return obj


def strip_pii(text: str, names=()) -> str:
    """LLM 전송 전 개인정보 제거: 주민번호·연락처·이메일·사번·성명."""
    if not text:
        return ""
    s = RRN_RE.sub("[주민번호 제거]", str(text))
    s = PHONE_RE.sub("[연락처 제거]", s)
    s = EMAIL_RE.sub("[이메일 제거]", s)
    s = EMPNO_RE.sub("[사번 제거]", s)
    for n in names:
        if n and len(str(n)) >= 2:
            s = s.replace(str(n), "[성명 제거]")
    return s


def mask_name(name) -> str:
    if not name:
        return ""
    name = str(name)
    if len(name) <= 1:
        return "*"
    return name[0] + "*" * (len(name) - 2) + name[-1] if len(name) > 2 else name[0] + "*"
