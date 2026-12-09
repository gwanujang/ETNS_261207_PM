"""개인정보 마스킹(화면·리포트·로그), 해시(문서 간 비교), 검출(ESRM·LLM 전송 전)."""
import hashlib
import hmac
import os
import re
import secrets

from config.settings import RUNTIME_DATA_DIR as DATA_DIR

RRN_RE = re.compile(r"(?<!\d)(\d{6})[-\s]?([0-9])\d{6}(?!\d)")
# 자릿수가 틀린 주민등록번호(형식 오류 셀)도 화면에 그대로 나오지 않도록: 6자리-4~8자리, 또는 붙여 쓴 11~14자리
RRN_LIKE_RE = re.compile(r"(?<!\d)(\d{6})(?:-\d{4,8}|\d{5,8})(?!\d)")
PHONE_RE = re.compile(r"(?<!\d)01[016789][-\s]?\d{3,4}[-\s]?\d{4}(?!\d)")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
EMPNO_RE = re.compile(r"\bE\d{3,}\b")


def mask_rrn(text) -> str:
    if text is None:
        return ""
    return RRN_RE.sub(lambda m: f"{m.group(1)}-{m.group(2)}******", str(text))


def mask_text(text) -> str:
    if text is None:
        return ""
    s = PHONE_RE.sub("010-****-****", mask_rrn(text))
    return RRN_LIKE_RE.sub(lambda m: f"{m.group(1)}-*******" if "*" not in m.group(0) else m.group(0), s)


def mask_obj(obj):
    if isinstance(obj, dict):
        return {k: mask_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [mask_obj(v) for v in obj]
    if isinstance(obj, str):
        return mask_text(obj)
    return obj


def mask_empno(emp_no) -> str:
    """사번: 앞 1자리와 끝 2자리만 남긴다(E001 → E*01). 같은 문서 안에서 직원끼리 구분은 되고 전체 사번은 드러나지 않는다."""
    s = "" if emp_no is None else str(emp_no)
    if len(s) <= 2:
        return "*" * len(s)
    if len(s) == 3:
        return s[0] + "*" + s[2]
    return s[0] + "*" * (len(s) - 3) + s[-2:]


def strip_pii(text, names=()) -> str:
    """LLM 전송 전 제거: 주민번호·연락처·이메일·사번·성명."""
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


def find_pii(text: str) -> list:
    """문자열에서 개인정보 패턴 검출(ESRM 가드·테스트용)."""
    hits = []
    if not text:
        return hits
    for label, rx in (("주민등록번호", RRN_RE), ("전화번호", PHONE_RE), ("이메일", EMAIL_RE), ("사번", EMPNO_RE)):
        if rx.search(text):
            hits.append(label)
    return hits


def _hmac_key() -> bytes:
    key = os.environ.get("PII_HMAC_KEY")
    if key:
        return key.encode("utf-8")
    p = DATA_DIR / ".pii_hmac_key"
    if not p.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        p.write_text(secrets.token_hex(32), encoding="utf-8")
    return p.read_text(encoding="utf-8").strip().encode("utf-8")


def normalize_rrn(rrn) -> str:
    return re.sub(r"\D", "", "" if rrn is None else str(rrn))


def pii_hash(value) -> str:
    """주민번호·사번 등 비교용 HMAC-SHA256(원문 저장 없이 문서 간 비교)."""
    return hmac.new(_hmac_key(), normalize_rrn(value).encode("utf-8") if value is not None else b"",
                    hashlib.sha256).hexdigest()


def pii_hash_text(value) -> str:
    return hmac.new(_hmac_key(), ("" if value is None else str(value)).encode("utf-8"), hashlib.sha256).hexdigest()
