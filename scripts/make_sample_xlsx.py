"""샘플 연말정산 결과 엑셀 생성(가상 직원·가상 주민번호, 결정적). YE-01~YE-15 오류를 의도적으로 주입한다.

생성 파일:
  samples/연말정산_C001_2026.xlsx        가나상사(가상) 20명, 오류 주입
  samples/연말정산_C001_2026_추가.xlsx   같은 고객사 추가분(다른 문서와 중복 기본공제 → YE-05)
  samples/연말정산_C002_2026.xlsx        다라물산(가상) 8명, 오류 거의 없음
  data/regression_docs/regression_2026.xlsx  회귀 테스트 고정 문서(첫 파일과 동일 내용)
"""
import random
import shutil
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from config.settings import REGRESSION_DOCS_DIR, SAMPLE_XLSX_DIR, load_config  # noqa: E402

NAMES = ["김하늘", "이도윤", "박서연", "최지호", "정예린", "강민준", "조수아", "윤시우", "장하린", "임준서",
         "한지안", "오서진", "서도현", "신유나", "권태윤", "황지유", "안승현", "송다인", "전우진", "홍채원",
         "유건우", "고나은", "문시온", "양하율"]
CREDIT_RATE = {"INS": 0.12, "MED": 0.15, "EDU": 0.15, "DON": 0.15, "CARD": 0.15}
CAP_2026 = {"INS": 144000, "MED": 1050000, "EDU": 450000, "CARD": 3000000, "DON": 2000000}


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
        amount = min(int(round(base * CREDIT_RATE[item])), CAP_2026[item])
        d = {"emp_no": no, "item": item, "target_rrn": target, "spent": base, "base": base, "rate": CREDIT_RATE[item],
             "amount": amount, "applied_cap": CAP_2026[item], "applied_year": self.ty}
        d.update(over)
        self.ded.append(d)
        return d

    def settle(self, no, gross, prepaid_delta=0, prior_ratio=1.0, **over):
        mine = [d for d in self.ded if d["emp_no"] == no]
        n_basic = sum(1 for d in self.dep if d["emp_no"] == no and d["basic"] == "Y")
        earned = int(min(gross * 0.2 + 7500000, 20000000))          # 샘플 계산(가상)
        personal = 1500000 * n_basic                                   # 샘플 계산(가상)
        card = sum(int(d["amount"]) for d in mine if d["item"] == "CARD")
        credit = sum(int(d["amount"]) for d in mine if d["item"] != "CARD")
        inc_total = earned + personal + card
        base = max(0, gross - inc_total)
        calc = int(base * 0.12)                                        # 샘플 계산(가상)
        decided = max(0, calc - credit)
        prepaid = decided + prepaid_delta
        r = {"emp_no": no, "gross": gross, "earned_deduction": earned, "personal_total": personal,
             "income_ded_total": inc_total, "tax_base": base, "calc_tax": calc, "credit_total": credit,
             "decided_tax": decided, "prepaid_tax": prepaid, "settle_tax": decided - prepaid}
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


def build_main():
    b = Builder("C001", seed=2026)
    rng = b.rng
    for i in range(1, 21):
        no = f"E{i:03d}"
        e = b.employee(no, NAMES[i - 1], rng.randint(1970, 1995), female=(i % 2 == 0))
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
        b.settle(no, gross, prepaid_delta=rng.randrange(-300000, 300000, 1000),
                 prior_ratio=(0.2 if i == 17 else rng.uniform(0.9, 1.1)))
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


def build_all(out_dir=SAMPLE_XLSX_DIR, reg_dir=REGRESSION_DOCS_DIR):
    main = build_main()
    p_main = out_dir / "연말정산_C001_2026.xlsx"
    main.save(p_main)
    build_extra(main).save(out_dir / "연말정산_C001_2026_추가.xlsx")
    build_c002().save(out_dir / "연말정산_C002_2026.xlsx")
    reg_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(p_main, reg_dir / "regression_2026.xlsx")
    return [p_main, out_dir / "연말정산_C001_2026_추가.xlsx", out_dir / "연말정산_C002_2026.xlsx", reg_dir / "regression_2026.xlsx"]


if __name__ == "__main__":
    for p in build_all():
        print("생성:", p.relative_to(BASE))
