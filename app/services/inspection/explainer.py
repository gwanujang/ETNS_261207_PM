"""오류 설명 문구. 기본은 템플릿, LLM은 선택(문구 다듬기만, 판정·수치에 영향 없음)."""
import re

from app.adapters.llm import LlmClient, NullLlmClient
from app.services import privacy

REASON_KO = {"not_registered": "부양가족으로 등록되지 않은 사람", "income": "소득요건을 충족하지 않는 가족",
             "age": "연령요건을 충족하지 않는 가족"}
REL_KO = {"1": "직계존속", "2": "배우자의 직계존속", "4": "직계비속", "5": "직계비속", "6": "형제자매"}


def won(v):
    try:
        return f"{int(round(float(v))):,}원"
    except (TypeError, ValueError):
        return str(v)


def _item_name(code):
    from config.settings import load_config
    return load_config("deduction_items")["items"].get(code, {}).get("name", code)


def template_text(f: dict) -> str:
    v, rid = dict(f.get("vars") or {}), f["rule_id"]
    if v.get("item") in load_item_codes():
        v["item"] = _item_name(v["item"])
    kind = v.get("kind")
    if rid == "YE-01":
        return f"기본공제 대상자의 연간 소득금액 {won(v['income'])}이 기준 {won(v['limit'])}을 초과합니다"
    if rid == "YE-02":
        return f"근로소득만 있는 부양가족의 총급여 {won(v['wage'])}이 기준 {won(v['limit'])}을 초과합니다"
    if rid == "YE-03":
        return f"{REL_KO.get(v.get('relation'), '부양가족')}의 연령 {v.get('age')}세가 기본공제 연령요건에 맞지 않습니다"
    if rid == "YE-04":
        return {"invalid_code": f"관계코드 '{v.get('code')}'는 유효한 코드가 아닙니다",
                "cohabit": "동거 요건이 필요한 관계인데 동거여부가 'Y'가 아닙니다",
                "duplicate_self": "같은 근로자에 본인(관계코드 0)이 두 번 등록되었습니다",
                "duplicate_spouse": "같은 근로자에 배우자(관계코드 3)가 두 번 등록되었습니다"}.get(kind, "관계요건 오류")
    if rid == "YE-05":
        if kind == "cross_document":
            return "같은 고객사·귀속연도의 다른 문서에서 같은 부양가족이 이미 기본공제되었습니다"
        return "같은 부양가족이 이 문서의 다른 근로자에게도 기본공제되었습니다"
    if rid == "YE-06":
        return f"{v.get('item')} 공제의 지출대상자가 {REASON_KO.get(v.get('reason'), '공제 요건 미충족 가족')}입니다"
    if rid == "YE-07":
        if kind == "senior":
            return f"경로우대 추가공제 대상 연령({v.get('limit')}세) 미만({v.get('age')}세)입니다"
        return "부녀자 공제와 한부모 공제가 동시에 적용되었습니다(한부모 우선)"
    if rid == "YE-08":
        if kind == "year":
            return f"적용 귀속연도가 {v.get('applied')}년으로 남아 있습니다"
        return f"적용 기준값 {won(v.get('prev'))}은 직전 귀속연도 기준값입니다(현재 {won(v.get('cur'))})"
    if rid == "YE-09":
        return f"{v.get('item')} 공제금액이 한도 {won(v.get('cap'))}을 초과합니다"
    if rid == "YE-10":
        if kind == "rate":
            return f"{v.get('item')} 공제율이 기준 공제율과 다릅니다"
        return f"{v.get('item')} 공제금액이 공제대상금액 {won(v.get('base'))} × 공제율 {v.get('rate')}과 다릅니다"
    chained = "(앞 단계 금액을 바로잡은 값 기준)" if v.get("chained") else ""
    if rid == "YE-11":
        return ("세액공제 합계가 공제내역·세액공제 항목 합산과 다릅니다" if kind == "credit"
                else "소득공제 합계가 근로소득공제 + 인적공제 + 소득공제 항목 합산과 다릅니다") + chained
    if rid == "YE-12":
        return {"tax_base": "과세표준이 총급여 − 소득공제 합계와 다릅니다",
                "decided": "결정세액이 산출세액 − 세액공제 합계와 다릅니다",
                "settle": "차감징수세액이 결정세액 − 기납부세액과 다릅니다"}.get(kind, "세액 산식 오류") + chained
    if rid == "YE-16":
        return f"근로소득공제가 총급여 {won(v.get('gross'))}에 구간별 공제율·한도를 적용한 값과 다릅니다"
    if rid == "YE-17":
        return (f"인적공제합계가 부양가족 시트 기준(기본공제 {v.get('basic_n')}명, 추가공제 {won(v.get('additional'))}) "
                "계산값과 다릅니다")
    if rid == "YE-18":
        return f"산출세액이 과세표준 {won(v.get('tax_base'))}에 기본세율(누진 구간)을 적용한 값과 다릅니다" + chained
    if rid == "YE-19":
        return (f"근로소득세액공제가 산출세액 기준 공제액 {won(v.get('credit'))}과 총급여 기준 한도 {won(v.get('limit'))} 중 "
                "적은 금액과 다릅니다") + chained
    if rid == "YE-20":
        return f"자녀세액공제가 공제 대상 자녀 {v.get('children')}명 기준 금액과 다릅니다"
    if rid == "YE-13":
        return {"required": f"필수값 '{v.get('column')}'이 비어 있습니다",
                "rrn": v.get("problem", "주민등록번호 형식 오류"),
                "not_number": f"'{v.get('column')}' 값이 숫자가 아닙니다",
                "negative": f"'{v.get('column')}' 값이 음수입니다",
                "normalize": f"'{v.get('column')}' 값이 문자 형식의 숫자입니다",
                "date": f"'{v.get('column')}' 값이 날짜 형식이 아닙니다"}.get(kind, "형식 오류")
    if rid == "YE-14":
        return f"전년 대비 {v.get('ratio')}% 변동했습니다(기준 ±{v.get('threshold')}%)"
    if rid == "YE-15":
        if kind == "year":
            return f"직원정보 귀속연도({v.get('file')})가 검수 귀속연도와 다릅니다"
        return "퇴사일이 귀속연도 이전입니다"
    return "검수 오류"


def load_item_codes():
    from config.settings import load_config
    return set(load_config("deduction_items")["items"])


def fmt_value(v, key=None):
    if v is None or v == "":
        return "(빈 값)"
    if key and str(key).endswith("year"):
        return str(v)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return f"{v:,}" if float(v).is_integer() else str(v)
    return privacy.mask_text(str(v))


def question(f: dict) -> str:
    loc = f"{f['sheet']} 시트 {f['cell']}"
    base = f"{loc}: {f['description']}."
    if f.get("suggested") is None:
        return base + " 확인이 필요합니다."
    return base + f" {fmt_value(f.get('current'))} → {fmt_value(f.get('suggested'))}(으)로 수정할까요?"


_NUM = re.compile(r"\d[\d,]*")


def _numbers(text):
    return {n.replace(",", "") for n in _NUM.findall(text or "")}


SYSTEM = ("너는 연말정산 검수 도구의 문구 편집기다. 주어진 오류 설명을 담당자가 읽기 쉬운 한국어 한 문장으로 다듬어라. "
          "사실·숫자를 추가하거나 바꾸지 말고, 판단을 덧붙이지 마라. 문장만 출력하라.")


def polish(client: LlmClient, text: str) -> tuple:
    """LLM으로 문구 다듬기. 입력에 없는 숫자가 나오면 폐기. → (문구, 'llm'|'template')"""
    if isinstance(client, NullLlmClient):
        return text, "template"
    safe = privacy.strip_pii(text)
    out = client.complete(SYSTEM, safe, max_tokens=300)
    if not out or len(out) > 300 or not _numbers(out) <= _numbers(safe) or privacy.find_pii(out):
        return text, "template"
    return out, "llm"
