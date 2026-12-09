"""샘플 연말정산 결과 엑셀 생성(가상 직원·가상 주민번호, 결정적). YE-01~YE-20 오류를 의도적으로 주입한다.

정산결과는 기준 DB 시드(params.json)의 법정 산식(근로소득공제·인적공제·기본세율·근로소득세액공제·자녀세액공제)으로 계산한다.

생성 파일:
  samples/연말정산_C001_2026.xlsx        가나상사(가상) 20명, 오류 주입
  samples/연말정산_C001_2026_추가.xlsx   같은 고객사 추가분(다른 문서와 중복 기본공제 → YE-05)
  samples/연말정산_C002_2026.xlsx        다라물산(가상) 8명, 오류 거의 없음
  samples/연말정산_C003_2026.xlsx        마바테크(가상) 20명, 첫 파일과 같은 오류 유형(다른 직원·금액)
  samples/연말정산_C002_2026_재제출.xlsx  다라물산(가상) 재검수 재제출(신규 입사자 1명, 새 오류 3건)
  samples/연말정산_C004_2026.xlsx        사아유통(가상) 12명, 부모 소득요건 기준 변경 시 재검토 대상 포함
  samples/연말정산_C005_2026.xlsx        자차식품(가상) 10명, 고객사·임직원 확인이 필요한 오류
  samples/연말정산_C001_2025.xlsx        가나상사(가상) 2025 귀속 경정, 2025 기준으로 검사
  data/regression_docs/regression_2026.xlsx  회귀 테스트 고정 문서(첫 파일과 동일 내용)
"""
import json
import random
import shutil
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from app.services.inspection.checks import bracket  # noqa: E402
from app.services.inspection.document import age_in  # noqa: E402
from config.settings import REGRESSION_DOCS_DIR, SAMPLE_XLSX_DIR, SEED_DIR, load_config  # noqa: E402

NAMES = ["김하늘", "이도윤", "박서연", "최지호", "정예린", "강민준", "조수아", "윤시우", "장하린", "임준서",
         "한지안", "오서진", "서도현", "신유나", "권태윤", "황지유", "안승현", "송다인", "전우진", "홍채원",
         "유건우", "고나은", "문시온", "양하율"]
CREDIT_RATE = {"INS": 0.12, "MED": 0.15, "EDU": 0.15, "DON": 0.15, "CARD": 0.15}
CAP_2026 = {"INS": 144000, "MED": 1050000, "EDU": 450000, "CARD": 3000000, "DON": 2000000}


def year_params(tax_year):
    """시드 기준(params.json)의 귀속연도 값 {rule_id: {key: value}}. 수치는 여기서만 읽는다."""
    data = json.loads((SEED_DIR / "params.json").read_text(encoding="utf-8"))
    out = {rid: {k: spec["value"] for k, spec in kv.items()} for rid, kv in data["defaults"].items()}
    for rid, kv in data["by_year"].get(str(tax_year), {}).items():
        out.setdefault(rid, {}).update({k: spec["value"] for k, spec in kv.items()})
    return out


def rrn(rng, year, month, day, female=False):
    if year >= 2000:
        g = "4" if female else "3"
    else:
        g = "2" if female else "1"
    return f"{year % 100:02d}{month:02d}{day:02d}-{g}{rng.randint(0, 999999):06d}"


class Builder:
    def __init__(self, client, seed, tax_year=2026):
        self.rng = random.Random(seed)
        self.client, self.ty = client, tax_year
        self.emp, self.dep, self.ded, self.res, self.prior = [], [], [], [], []

    def employee(self, no, name, birth_year, female=False, **over):
        r = self.rng
        e = {"client_code": self.client, "emp_no": no, "name": name,
             "rrn": rrn(r, birth_year, r.randint(1, 12), r.randint(1, 28), female),
             "hire_date": f"{r.randint(2012, 2024)}-{r.randint(1, 12):02d}-01", "leave_date": None, "tax_year": self.ty}
        e.update(over)
        self.emp.append(e)
        self.dep.append({"emp_no": no, "relation": "0", "name": name, "rrn": e["rrn"], "disabled": "N", "cohabit": "Y",
                         "income": None, "wage": None, "basic": "Y", "senior": "N", "woman": "N", "single_parent": "N"})
        return e

    def dependent(self, no, relation, name, birth_year, female=False, **over):
        r = self.rng
        d = {"emp_no": no, "relation": relation, "name": name,
             "rrn": rrn(r, birth_year, r.randint(1, 12), r.randint(1, 28), female),
             "disabled": "N", "cohabit": "Y", "income": 0, "wage": None, "basic": "Y", "senior": "N", "woman": "N",
             "single_parent": "N"}
        d.update(over)
        self.dep.append(d)
        return d

    def deduction(self, no, item, base, target=None, **over):
        cap = year_params(self.ty)["YE-09"]["caps"][item] if self.ty != 2026 else CAP_2026[item]   # 귀속연도의 한도
        amount = min(int(round(base * CREDIT_RATE[item])), cap)
        d = {"emp_no": no, "item": item, "target_rrn": target, "spent": base, "base": base, "rate": CREDIT_RATE[item],
             "amount": amount, "applied_cap": cap, "applied_year": self.ty}
        d.update(over)
        self.ded.append(d)
        return d

    def settle(self, no, gross, prepaid_delta=0, prior_ratio=1.0, force=None, **over):
        """정산결과 한 행을 법정 산식(기준 DB 시드 params.json의 귀속연도 값)으로 계산한다.

        force: 상위 단계 값을 틀린 값으로 고정하고 그 뒤 단계는 그 값으로 이어서 계산(현실적인 오류 주입).
        over: 계산이 끝난 뒤 칸 값만 덮어쓰기.
        """
        force = force or {}
        P = year_params(self.ty)
        mine = [d for d in self.ded if d["emp_no"] == no]
        deps = [d for d in self.dep if d["emp_no"] == no]
        n_basic = sum(1 for d in deps if d["basic"] == "Y")
        add = P["YE-17"]["additional_amounts"]
        extra = sum(add[k] for d in deps if d["basic"] == "Y" for k in ("senior", "disabled", "woman", "single_parent")
                    if d.get(k) == "Y" and not (k == "woman" and d.get("single_parent") == "Y"))
        rels, min_age = P["YE-20"]["child_relations"], P["YE-20"]["child_min_age"]
        kids = sum(1 for d in deps if d["basic"] == "Y" and d["relation"] in rels
                   and age_in(d["rrn"], self.ty) is not None and age_in(d["rrn"], self.ty) >= min_age)
        amts = P["YE-20"]["child_credit_amounts"]
        top = max(int(k) for k in amts)
        child = 0 if kids == 0 else amts.get(str(kids)) or amts[str(top)] + P["YE-20"]["child_credit_extra"] * (kids - top)

        def v(col, value):
            return force.get(col, int(value))

        earned = v("earned_deduction", min(bracket(gross, P["YE-16"]["earned_ded_brackets"]), P["YE-16"]["earned_ded_cap"]))
        personal = v("personal_total", P["YE-17"]["basic_amount"] * n_basic + extra)
        card = sum(int(d["amount"]) for d in mine if d["item"] == "CARD")
        inc_total = v("income_ded_total", earned + personal + card)
        base = v("tax_base", max(0, gross - inc_total))
        calc = v("calc_tax", bracket(base, P["YE-18"]["tax_rate_brackets"]))
        e_credit = v("earned_credit", min(bracket(calc, P["YE-19"]["earned_credit_brackets"]),
                                          bracket(gross, P["YE-19"]["earned_credit_limits"])))
        c_credit = v("child_credit", child)
        credit = v("credit_total", sum(int(d["amount"]) for d in mine if d["item"] != "CARD") + e_credit + c_credit)
        decided = v("decided_tax", max(0, calc - credit))
        prepaid = max(0, decided + prepaid_delta)   # 기납부세액은 음수가 될 수 없다
        r = {"emp_no": no, "gross": gross, "earned_deduction": earned, "personal_total": personal,
             "income_ded_total": inc_total, "tax_base": base, "calc_tax": calc, "earned_credit": e_credit,
             "child_credit": c_credit, "credit_total": credit, "decided_tax": decided, "prepaid_tax": prepaid,
             "settle_tax": decided - prepaid}
        r.update(over)
        self.res.append(r)
        self.prior.append({"emp_no": no, "gross": int(gross * 0.96), "decided_tax": int(decided * prior_ratio) if decided else 0,
                           "dependents": n_basic - 1})
        return r

    def save(self, path):
        tpl = load_config("xlsx_template")["sheets"]
        wb = Workbook()
        wb.remove(wb.active)
        data = {"employees": self.emp, "dependents": self.dep, "deductions": self.ded, "results": self.res, "prior": self.prior}
        for key, spec in tpl.items():
            ws = wb.create_sheet(spec["name"])
            ws.append(list(spec["columns"].values()))
            for c in ws[1]:
                c.font = Font(bold=True)
                c.fill = PatternFill("solid", fgColor="E2EFDA")
            for row in data[key]:
                ws.append([row.get(k) for k in spec["columns"]])
            for i in range(1, len(spec["columns"]) + 1):
                ws.column_dimensions[ws.cell(1, i).column_letter].width = 16
        path.parent.mkdir(parents=True, exist_ok=True)
        wb.save(path)


def build_main(client="C001", seed=2026, name_offset=0):
    """오류를 주입한 20명 파일. client·seed·name_offset을 바꾸면 다른 고객사의 다른 가상 파일이 된다(같은 오류 유형)."""
    b = Builder(client, seed=seed)
    rng = b.rng
    for i in range(1, 21):
        no = f"E{i:03d}"
        e = b.employee(no, NAMES[(i - 1 + name_offset) % len(NAMES)], rng.randint(1970, 1995), female=(i % 2 == 0))
        gross = rng.randrange(32000000, 88000000, 100000)
        b.deduction(no, "INS", 1000000)
        b.deduction(no, "MED", rng.randrange(300000, 2000000, 10000))
        b.deduction(no, "CARD", rng.randrange(2000000, 9000000, 10000))
        if i == 1:
            spouse = b.dependent(no, "3", "가상배우자", 1985, female=True)
        if i == 2:  # YE-01 부모 소득 120만원(샘플 기준 100만원 초과)
            b.dependent(no, "1", "가상부모가", 1952, income=1200000)
        if i == 3:  # YE-02 자녀 근로소득 총급여 초과
            b.dependent(no, "4", "가상자녀나", 2007, wage=6000000, income=None)
        if i == 4:  # YE-03 자녀 연령 초과
            b.dependent(no, "4", "가상자녀다", 2001)
        if i == 5:  # YE-04 형제자매 비동거 + 잘못된 관계코드
            b.dependent(no, "6", "가상형제라", 2012, cohabit="N")
            b.dependent(no, "9", "가상기타마", 1990)
        if i in (6, 7):  # YE-05 같은 부모를 두 직원이 기본공제
            if i == 6:
                shared = b.dependent(no, "1", "가상부모바", 1950, female=True)
            else:
                d = dict(shared)
                d.update({"emp_no": no, "relation": "2"})
                b.dep.append(d)
        if i == 8:  # YE-06 소득요건 미충족 가족(기본공제 N)의 교육비 공제
            fam = b.dependent(no, "1", "가상부모사", 1954, income=3000000, basic="N")
            b.deduction(no, "EDU", 1000000, target=fam["rrn"])
        if i == 9:  # YE-07 경로우대 연령 미달 + 부녀자·한부모 동시
            b.dependent(no, "1", "가상부모아", 1960, senior="Y")
            self_row = next(d for d in b.dep if d["emp_no"] == no and d["relation"] == "0")
            self_row.update({"woman": "Y", "single_parent": "Y"})
        if i == 10:  # YE-08 직전 연도 기준값·귀속연도 잔존
            ins = next(d for d in b.ded if d["emp_no"] == no and d["item"] == "INS")
            ins.update({"applied_cap": 120000, "applied_year": 2025})
        if i == 11:  # YE-09 보험료 공제금액 한도 초과
            ins = next(d for d in b.ded if d["emp_no"] == no and d["item"] == "INS")
            ins.update({"base": 2000000, "spent": 2000000, "amount": 200000})
        if i == 12:  # YE-10 의료비 공제율 산식 불일치
            med = next(d for d in b.ded if d["emp_no"] == no and d["item"] == "MED")
            med.update({"base": 1000000, "spent": 1000000, "amount": 140000})
        if i == 20:  # 다른 문서와 중복 대상(YE-05 cross)
            b.dependent(no, "1", "가상부모자", 1949)
        if i == 12:  # YE-20 대상 자녀(만 8세 이상)
            b.dependent(no, "4", "가상자녀하", 2016)
        prepaid_delta = rng.randrange(-300000, 300000, 1000)
        prior_ratio = 0.2 if i == 17 else rng.uniform(0.9, 1.1)
        force = {}
        if i == 1:    # YE-17 인적공제에서 배우자 누락(본인만 150만원) → 이후 단계도 그 값으로 계산됨
            force = {"personal_total": 1500000}
        if i == 16:   # YE-16 근로소득공제를 구간 산식이 아닌 값으로 입력
            force = {"earned_deduction": 11000000}
        if i == 20:   # YE-18 산출세액을 단일세율 15%로 계산
            force = {"calc_tax": None}
        if i == 5:    # YE-19 근로소득세액공제 한도 미적용
            force = {"earned_credit": None}
        if i == 12:   # YE-20 자녀세액공제 누락
            force = {"child_credit": 0}
        if force.get("calc_tax", 1) is None or force.get("earned_credit", 1) is None:
            probe = b.settle(no, gross)
            b.res.pop()
            b.prior.pop()
            if "calc_tax" in force:
                force["calc_tax"] = int(probe["tax_base"] * 0.15)
            if "earned_credit" in force:
                force["earned_credit"] = bracket(probe["calc_tax"], year_params(b.ty)["YE-19"]["earned_credit_brackets"])
        b.settle(no, gross, prepaid_delta=prepaid_delta, prior_ratio=prior_ratio, force=force)
    res = {r["emp_no"]: r for r in b.res}
    for no, delta in (("E013", 10000),            # YE-11 소액 합계 오류(자동 수정 대상)
                      ("E019", 500000)):          # YE-11 고액 합계 오류(자동 수정 제외)
        r = res[no]
        r["credit_total"] += delta
        r["decided_tax"] = max(0, r["calc_tax"] - r["credit_total"])
        r["settle_tax"] = r["decided_tax"] - r["prepaid_tax"]
    res["E014"]["decided_tax"] += 30000           # YE-12 결정세액 산식 오류
    res["E015"]["gross"] = f"{res['E015']['gross']:,}"   # YE-13 문자 형식 숫자
    next(e for e in b.emp if e["emp_no"] == "E016")["rrn"] = "850101-123456"   # YE-13 주민번호 형식
    next(e for e in b.emp if e["emp_no"] == "E018")["tax_year"] = 2025          # YE-15 귀속연도 불일치
    return b


def build_extra(main):
    b = Builder("C001", seed=77)
    b.employee("E021", NAMES[20], 1988)
    shared = next(d for d in main.dep if d["emp_no"] == "E020" and d["relation"] == "1")
    d = dict(shared)
    d.update({"emp_no": "E021", "relation": "2"})
    b.dep.append(d)
    b.deduction("E021", "INS", 1000000)
    b.settle("E021", 45000000)
    return b


def build_c002():
    b = Builder("C002", seed=8)
    for i in range(1, 9):
        no = f"E{100 + i:03d}"
        b.employee(no, NAMES[(i + 7) % len(NAMES)], 1975 + i, female=(i % 2 == 1))
        b.deduction(no, "INS", 800000)
        b.deduction(no, "CARD", 5000000)
        b.settle(no, 40000000 + i * 2500000)
    return b


def _fix_totals(r):
    r["decided_tax"] = max(0, r["calc_tax"] - r["credit_total"])
    r["settle_tax"] = r["decided_tax"] - r["prepaid_tax"]


def build_c002_resubmit():
    """다라물산(가상) 재검수용 재제출 파일: 처음 파일 + 신규 입사자 1명, 새로 생긴 오류 3건."""
    b = build_c002()
    b.employee("E109", NAMES[21], 1993, female=True)
    b.deduction("E109", "INS", 2000000, amount=200000)                     # YE-09 보험료 공제 한도 초과
    b.deduction("E109", "CARD", 4000000)
    b.settle("E109", 39000000)
    res = {r["emp_no"]: r for r in b.res}
    res["E103"]["decided_tax"] += 20000                                    # YE-12 결정세액 산식 오류
    b.dependent("E106", "4", "가상자녀가", 2001)                           # YE-03 자녀 연령 초과
    return b


def build_c004():
    """사아유통(가상) 12명. 부모 소득 120만원 1명은 소득요건 기준이 150만원으로 오르면 결과가 달라진다(마감 후 정정 검토)."""
    b = Builder("C004", seed=404)
    rng = b.rng
    for i in range(1, 13):
        no = f"E{200 + i:03d}"
        b.employee(no, NAMES[(i + 3) % len(NAMES)], rng.randint(1972, 1994), female=(i % 3 == 0))
        b.deduction(no, "INS", 900000)
        b.deduction(no, "CARD", rng.randrange(3000000, 8000000, 10000))
        if i in (2, 5, 9):
            b.dependent(no, "4", f"가상자녀{i}", 2013 + i % 4)               # 자녀세액공제 대상(정상)
        if i == 3:
            b.dependent(no, "1", "가상부모가", 1951, income=1200000)          # YE-01 부모 소득 120만원(기준 150만원으로 오르면 정상)
        if i == 7:
            b.dependent(no, "2", "가상부모나", 1948, female=True, income=2600000)   # YE-01 부모 소득 260만원
        if i == 4:
            b.dependent(no, "4", "가상자녀다", 2002)                          # YE-03 자녀 연령 초과
        if i == 6:
            ins = next(d for d in b.ded if d["emp_no"] == no and d["item"] == "INS")
            ins.update({"base": 2000000, "spent": 2000000, "amount": 200000})   # YE-09 한도 초과
        b.settle(no, rng.randrange(34000000, 82000000, 100000), prepaid_delta=rng.randrange(-200000, 200000, 1000))
    res = {r["emp_no"]: r for r in b.res}
    res["E210"]["gross"] = f"{res['E210']['gross']:,}"                     # YE-13 문자 형식 숫자
    res["E211"]["decided_tax"] += 40000                                    # YE-12 결정세액 산식 오류
    return b


def build_c005():
    """자차식품(가상) 10명. 고객사 확인이 필요한 중복 공제와 임직원 자료가 필요한 오류가 섞여 있다."""
    b = Builder("C005", seed=505)
    rng = b.rng
    shared = None
    for i in range(1, 11):
        no = f"E{300 + i:03d}"
        b.employee(no, NAMES[(i + 12) % len(NAMES)], rng.randint(1970, 1996), female=(i % 2 == 1))
        b.deduction(no, "INS", 1000000)
        b.deduction(no, "MED", rng.randrange(400000, 1800000, 10000))
        b.deduction(no, "CARD", rng.randrange(2000000, 7000000, 10000))
        if i == 2:
            shared = b.dependent(no, "1", "가상부모라", 1949)                 # YE-05 같은 부모를 두 직원이 기본공제
        if i == 3:
            d = dict(shared)
            d.update({"emp_no": no, "relation": "2"})
            b.dep.append(d)
        if i == 4:
            b.dependent(no, "4", "가상자녀마", 2006, wage=7000000, income=None)   # YE-02 자녀 근로소득 초과
        if i == 5:
            fam = b.dependent(no, "1", "가상부모바", 1955, income=3200000, basic="N")
            b.deduction(no, "EDU", 900000, target=fam["rrn"])                # YE-06 기본공제 아닌 가족의 교육비
        if i == 6:
            med = next(d for d in b.ded if d["emp_no"] == no and d["item"] == "MED")
            med.update({"base": 1200000, "spent": 1200000, "amount": 170000})   # YE-10 의료비 공제율 불일치
        force = {"earned_deduction": 10500000} if i == 7 else {}              # YE-16 근로소득공제 값 직접 입력
        b.settle(no, rng.randrange(33000000, 76000000, 100000), prepaid_delta=rng.randrange(-250000, 250000, 1000), force=force)
    r = next(x for x in b.res if x["emp_no"] == "E308")
    r["credit_total"] += 10000                                             # YE-11 소액 합계 오류(자동 수정 대상)
    _fix_totals(r)
    return b


def build_c001_2025():
    """가나상사(가상) 2025 귀속 경정 검수 12명: 2025 기준(소득요건·보험료 한도)으로 검사돼야 하는 파일."""
    b = Builder("C001", seed=2025, tax_year=2025)
    rng = b.rng
    for i in range(1, 13):
        no = f"E{i:03d}"
        b.employee(no, NAMES[i - 1], rng.randint(1970, 1995), female=(i % 2 == 0))
        b.deduction(no, "INS", 1000000)
        b.deduction(no, "CARD", rng.randrange(2000000, 8000000, 10000))
        if i == 1:
            b.dependent(no, "3", "가상배우자", 1984, female=True)
        if i == 4:
            b.dependent(no, "1", "가상부모가", 1953, income=1300000)          # YE-01 2025 기준 소득 초과
        if i == 9:
            ins = next(d for d in b.ded if d["emp_no"] == no and d["item"] == "INS")
            ins.update({"base": 1200000, "spent": 1200000, "amount": 144000, "applied_cap": 144000})   # YE-09 2026 한도 적용
        force = {"personal_total": 1500000} if i == 1 else {}                # YE-17 배우자 인적공제 누락
        b.settle(no, rng.randrange(30000000, 80000000, 100000), prepaid_delta=rng.randrange(-300000, 300000, 1000), force=force)
    return b


EXTRA_SAMPLES = {   # 급한 순서 시연용 추가 샘플(고객사·귀속연도마다 하나, 기존 샘플과 겹치지 않음)
    "연말정산_C002_2026_재제출.xlsx": build_c002_resubmit,
    "연말정산_C004_2026.xlsx": build_c004,
    "연말정산_C005_2026.xlsx": build_c005,
    "연말정산_C001_2025.xlsx": build_c001_2025,
}


def build_extras(out_dir=SAMPLE_XLSX_DIR):
    out = []
    for name, fn in EXTRA_SAMPLES.items():
        fn().save(out_dir / name)
        out.append(out_dir / name)
    return out


def build_all(out_dir=SAMPLE_XLSX_DIR, reg_dir=REGRESSION_DOCS_DIR):
    main = build_main()
    p_main = out_dir / "연말정산_C001_2026.xlsx"
    main.save(p_main)
    build_extra(main).save(out_dir / "연말정산_C001_2026_추가.xlsx")
    build_c002().save(out_dir / "연말정산_C002_2026.xlsx")
    build_main("C003", seed=303, name_offset=9).save(out_dir / "연말정산_C003_2026.xlsx")   # 마바테크(가상): 고객사 고유 파일
    reg_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(p_main, reg_dir / "regression_2026.xlsx")
    return [p_main, out_dir / "연말정산_C001_2026_추가.xlsx", out_dir / "연말정산_C002_2026.xlsx",
            out_dir / "연말정산_C003_2026.xlsx", reg_dir / "regression_2026.xlsx", *build_extras(out_dir)]


if __name__ == "__main__":
    for p in build_all():
        print("생성:", p.relative_to(BASE))
