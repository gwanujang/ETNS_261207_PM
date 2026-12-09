"""MVP 확인용 가상 엑셀 자료 묶음 생성(가상 직원·가상 주민번호, 결정적).

기존 samples/*.xlsx(시연용 3종)와 별도로, 상황별로 확인할 수 있는 자료를 samples/가상자료/ 에 만든다.
고객사·ESRM 요청 번호는 data/seed/esrm_mock_requests.json 의 모의 요청과 맞춰 두었다.

  01_정상_마바테크_C003_2026.xlsx      30명, 오류 0건 기대(중도 퇴사·연중 입사·다양한 가족 구성)
  02_규칙별오류_마바테크_C003_2026.xlsx  21명, 직원마다 YE-01~YE-20 중 하나씩 주입(YE-16~20은 뒤 단계 연쇄 지적 포함)
  03_대용량_사아유통_C004_2026.xlsx     300명, 무작위 24건 주입(성능·목록 확인)
  04_전년도_가나상사_C001_2025.xlsx     2025 귀속(2025 기준값 사용), 2건 주입
  05_양식오류_시트누락.xlsx            '전년결과' 시트 없음 → 업로드 시 양식 오류
  06_양식오류_헤더누락.xlsx            필수 헤더 '사번'·'주민등록번호' 없음 → 업로드 시 양식 오류
  가상자료_정답표.xlsx                 파일별 주입 내용(사번·시트·규칙·설명)과 업로드 정보

실행:  .\\.venv\\Scripts\\python.exe scripts\\make_mock_dataset.py
"""
import random
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from config.settings import SAMPLE_XLSX_DIR  # noqa: E402
from app.services.inspection.checks import bracket  # noqa: E402
from scripts.make_sample_xlsx import CREDIT_RATE, Builder, rrn, year_params  # noqa: E402

OUT_DIR = SAMPLE_XLSX_DIR / "가상자료"
CAPS = {
    2025: {"INS": 120000, "MED": 1050000, "EDU": 450000, "CARD": 3000000, "DON": 2000000},
    2026: {"INS": 144000, "MED": 1050000, "EDU": 450000, "CARD": 3000000, "DON": 2000000},
}
SURNAMES = "김이박최정강조윤장임한오서신권황안송전홍유고문양손배백허남심노"
GIVEN = ["민준", "서연", "도윤", "하은", "시우", "지유", "주원", "서윤", "예준", "지아", "하준", "수아", "지호", "채원",
         "건우", "다은", "우진", "소율", "현우", "예린", "선우", "지민", "연우", "윤서", "유준", "하린", "정우", "가은",
         "승현", "나연", "태윤", "수빈", "은호", "아린", "재원", "시은"]


class YearBuilder(Builder):
    """귀속연도별 한도로 공제금액을 계산하는 Builder."""

    def __init__(self, client, seed, tax_year=2026):
        super().__init__(client, seed, tax_year)
        self.caps = CAPS[tax_year]
        self.key = []          # 정답표 행: (사번, 시트, 규칙, 설명)

    def deduction(self, no, item, base, target=None, **over):
        amount = min(int(round(base * CREDIT_RATE[item])), self.caps[item])
        d = {"emp_no": no, "item": item, "target_rrn": target, "spent": base, "base": base, "rate": CREDIT_RATE[item],
             "amount": amount, "applied_cap": self.caps[item], "applied_year": self.ty}
        d.update(over)
        self.ded.append(d)
        return d

    def name(self):
        return self.rng.choice(SURNAMES) + self.rng.choice(GIVEN)

    def note(self, no, sheet, rule, desc):
        self.key.append((no, sheet, rule, desc))

    def dep_row(self, no, relation):
        return next(d for d in self.dep if d["emp_no"] == no and d["relation"] == relation)

    def ded_row(self, no, item):
        return next(d for d in self.ded if d["emp_no"] == no and d["item"] == item)

    def res_row(self, no):
        return next(r for r in self.res if r["emp_no"] == no)

    def emp_row(self, no):
        return next(e for e in self.emp if e["emp_no"] == no)


def clean_employee(b, no, *, family=True):
    """오류 없는 직원 1명(가족·공제·정산·전년 포함). 생년은 요건을 모두 만족하도록 고른다."""
    r, ty = b.rng, b.ty
    female = r.random() < 0.5
    birth = r.randint(1972, 1996)
    b.employee(no, b.name(), birth, female=female)
    if r.random() < 0.15:  # 연중 입사
        b.emp_row(no)["hire_date"] = f"{ty}-{r.randint(2, 9):02d}-01"
    targets = []
    if family:
        if birth < 1994 and r.random() < 0.6:
            b.dependent(no, "3", b.name(), birth + r.randint(-3, 3), female=not female)
        if birth < 1990:
            for _ in range(r.choice((0, 1, 1, 2))):
                kid = b.dependent(no, "4", b.name(), r.randint(max(ty - 19, birth + 25), ty - 1), female=r.random() < 0.5)
                targets.append(kid["rrn"])
        if r.random() < 0.3:
            pby = r.randint(1940, ty - 61)
            b.dependent(no, r.choice("12"), b.name(), pby, female=r.random() < 0.5,
                        senior="Y" if ty - pby >= 70 else "N", cohabit=r.choice("YN"))
        if r.random() < 0.05:  # 장애인 형제자매(연령 요건 예외)
            b.dependent(no, "6", b.name(), r.randint(1975, 1995), disabled="Y")
    b.deduction(no, "INS", r.randrange(600000, 1200001, 10000))
    b.deduction(no, "MED", r.randrange(200000, 2500001, 10000))
    b.deduction(no, "CARD", r.randrange(3000000, 15000001, 10000))
    if targets:
        b.deduction(no, "EDU", r.randrange(500000, 3000001, 10000), target=r.choice(targets))
    if r.random() < 0.2:
        b.deduction(no, "DON", r.randrange(100000, 1500001, 10000))
    b.settle(no, r.randrange(30000000, 95000001, 100000), prepaid_delta=r.randrange(-400000, 400001, 1000),
             prior_ratio=r.uniform(0.85, 1.15))


def resettle(b, no):
    """부양가족을 나중에 붙인 직원의 정산결과를 다시 계산(인적공제·자녀세액공제가 부양가족 시트와 맞도록)."""
    old = b.res_row(no)
    pr = next(p for p in b.prior if p["emp_no"] == no)
    i, j = b.res.index(old), b.prior.index(pr)
    ratio = pr["decided_tax"] / old["decided_tax"] if old["decided_tax"] else 1.0
    b.res.remove(old)
    b.prior.remove(pr)
    b.settle(no, old["gross"], prepaid_delta=old["prepaid_tax"] - old["decided_tax"], prior_ratio=ratio)
    b.res.insert(i, b.res.pop())
    b.prior.insert(j, b.prior.pop())


def recompute_settle(row):
    row["decided_tax"] = max(0, row["calc_tax"] - row["credit_total"])
    row["settle_tax"] = row["decided_tax"] - row["prepaid_tax"]


# ── 01 정상 ──────────────────────────────────────────────────
def build_clean():
    b = YearBuilder("C003", seed=3001)
    for i in range(1, 31):
        clean_employee(b, f"M{i:03d}")
    leaver = b.emp_row("M007")
    leaver["leave_date"] = "2026-06-30"
    b.note("M007", "직원정보", "-", "귀속연도 중 퇴사(2026-06-30) — 정상, 오류 아님")
    return b


# ── 02 규칙별 ────────────────────────────────────────────────
def build_rule_by_rule():
    b = YearBuilder("C003", seed=3002)
    nos = [f"R{i:03d}" for i in range(1, 22)]
    for no in nos:
        clean_employee(b, no, family=False)
    b.res.clear()
    b.prior.clear()

    b.dependent("R001", "1", b.name(), 1955, income=1500000)
    b.note("R001", "부양가족", "YE-01", "부모 연간소득금액 150만원(기준 100만원 초과)인데 기본공제 Y")
    b.dependent("R002", "4", b.name(), 2008, income=None, wage=7000000)
    b.note("R002", "부양가족", "YE-02", "자녀 근로소득 총급여 700만원(기준 500만원 초과)인데 기본공제 Y")
    b.dependent("R003", "4", b.name(), 2003)
    b.note("R003", "부양가족", "YE-03", "자녀 만 23세(기준 20세 초과)인데 기본공제 Y")
    b.dependent("R004", "6", b.name(), 2013, cohabit="N")
    b.note("R004", "부양가족", "YE-04", "형제자매 비동거인데 기본공제 Y")
    shared = b.dependent("R005", "1", b.name(), 1951, female=True, senior="Y")
    dup = dict(shared)
    dup.update({"emp_no": "R006", "relation": "2"})
    b.dep.append(dup)
    b.note("R006", "부양가족", "YE-05", "R005의 부모를 R006도 기본공제(같은 문서 안 중복)")
    fam = b.dependent("R007", "1", b.name(), 1956, income=3000000, basic="N")
    b.deduction("R007", "EDU", 1000000, target=fam["rrn"])
    b.note("R007", "공제내역", "YE-06", "소득요건 미충족 부모(기본공제 N) 대상 교육비 공제")
    b.dependent("R008", "1", b.name(), 1961, senior="Y")
    b.note("R008", "부양가족", "YE-07", "만 65세 부모에 경로우대 Y(기준 70세 미만)")
    b.ded_row("R009", "INS").update({"applied_cap": 120000, "applied_year": 2025})
    b.note("R009", "공제내역", "YE-08", "보험료 적용기준값·적용귀속연도가 2025 값 그대로(2건)")
    b.ded_row("R010", "INS").update({"spent": 2000000, "base": 2000000, "amount": 200000})
    b.note("R010", "공제내역", "YE-09", "보험료 공제금액 20만원 > 한도 14.4만원")
    b.ded_row("R011", "MED").update({"spent": 1000000, "base": 1000000, "amount": 140000})
    b.note("R011", "공제내역", "YE-10", "의료비 100만원×15%=15만원인데 14만원 입력")

    b.dependent("R017", "3", b.name(), 1984, female=True)
    b.dependent("R021", "4", b.name(), 2015)
    b.dependent("R021", "4", b.name(), 2017, female=True)
    force = {"R016": {}, "R017": {"personal_total": 1500000}, "R018": {"earned_deduction": 11000000},
             "R020": {"earned_credit": None}, "R021": {"child_credit": 250000}}
    for no in nos:
        gross = b.rng.randrange(40000000, 90000001, 100000)
        kw = dict(prepaid_delta=b.rng.randrange(-300000, 300001, 1000),
                  prior_ratio=0.2 if no == "R015" else b.rng.uniform(0.9, 1.1))
        f = dict(force.get(no, {}))
        if no in ("R019", "R020"):     # 산출세액·세액공제를 틀린 방식으로 계산하려면 맞는 값을 먼저 구한다
            probe = b.settle(no, gross)
            b.res.pop()
            b.prior.pop()
            if no == "R019":
                f["calc_tax"] = int(probe["tax_base"] * 0.15)
            else:
                f["earned_credit"] = bracket(probe["calc_tax"], year_params(b.ty)["YE-19"]["earned_credit_brackets"])
        b.settle(no, gross, force=f, **kw)
    r = b.res_row("R012")
    r["credit_total"] += 10000
    recompute_settle(r)
    b.note("R012", "정산결과", "YE-11", "세액공제합계가 공제내역 합보다 1만원 많음(소액 → 자동 수정 대상)")
    b.res_row("R013")["decided_tax"] += 30000
    b.note("R013", "정산결과", "YE-12", "결정세액 = 산출세액 − 세액공제합계 와 3만원 차이")
    r = b.res_row("R014")
    r["gross"] = f"{r['gross']:,}"
    b.note("R014", "정산결과", "YE-13", "총급여가 '52,300,000' 같은 문자 형식(숫자 정리 제안)")
    b.note("R015", "정산결과", "YE-14", "결정세액이 전년 대비 400% 급증(사유 확인 요청)")
    b.emp_row("R016")["tax_year"] = 2025
    b.note("R016", "직원정보", "YE-15", "직원정보 귀속연도 2025(문서는 2026)")
    b.note("R017", "정산결과", "YE-17", "배우자 기본공제 Y인데 인적공제합계 150만원(본인만) → 이후 단계도 연쇄 지적(YE-11·12·18)")
    b.note("R018", "정산결과", "YE-16", "근로소득공제 1,100만원(구간 산식과 다름) → 소득공제합계·과세표준 등 연쇄 지적")
    b.note("R019", "정산결과", "YE-18", "산출세액을 과세표준 × 15% 단일세율로 계산 → 결정·차감세액 연쇄 지적")
    b.note("R020", "정산결과", "YE-19", "근로소득세액공제에 총급여별 한도 미적용 → 세액공제합계·결정세액 연쇄 지적")
    b.note("R021", "정산결과", "YE-20", "만 8세 이상 자녀 2명인데 자녀세액공제 25만원(1명 기준) → 세액공제합계 연쇄 지적")
    return b


# ── 03 대용량 ────────────────────────────────────────────────
def build_large():
    b = YearBuilder("C004", seed=4004)
    nos = [f"S{i:04d}" for i in range(1, 301)]
    for no in nos:
        clean_employee(b, no)
    r = b.rng
    picks = r.sample(nos, 24)
    menu = ["YE-01", "YE-03", "YE-07", "YE-09", "YE-10", "YE-11", "YE-12", "YE-13", "YE-13r", "YE-15"]
    for idx, no in enumerate(picks):
        kind = menu[idx % len(menu)]
        if kind == "YE-01":
            b.dependent(no, "2", b.name(), 1950, income=2400000)
            resettle(b, no)
            b.note(no, "부양가족", "YE-01", "배우자 부모 소득 240만원인데 기본공제 Y")
        elif kind == "YE-03":
            b.dependent(no, "5", b.name(), 2000)
            resettle(b, no)
            b.note(no, "부양가족", "YE-03", "손자녀 등(코드 5) 만 26세인데 기본공제 Y")
        elif kind == "YE-07":
            b.dependent(no, "1", b.name(), 1963, senior="Y")
            resettle(b, no)
            b.note(no, "부양가족", "YE-07", "만 63세 부모에 경로우대 Y")
        elif kind == "YE-09":
            med = b.ded_row(no, "MED")
            delta = 1350000 - med["amount"]
            med.update({"spent": 9000000, "base": 9000000, "amount": 1350000})
            row = b.res_row(no)                 # 정산결과 합계는 공제내역과 맞춰 둔다(YE-09만 보이게)
            row["credit_total"] += delta
            recompute_settle(row)
            prior = next(p for p in b.prior if p["emp_no"] == no)
            prior["decided_tax"] = row["decided_tax"]       # 전년 대비 급변(YE-14)이 덤으로 생기지 않게
            b.note(no, "공제내역", "YE-09", "의료비 공제금액 135만원 > 한도 105만원")
        elif kind == "YE-10":
            b.ded_row(no, "INS").update({"rate": 0.15})
            b.note(no, "공제내역", "YE-10", "보험료 공제율 15%로 입력(기준 12%)")
        elif kind == "YE-11":
            row = b.res_row(no)
            row["credit_total"] += 250000
            recompute_settle(row)
            b.note(no, "정산결과", "YE-11", "세액공제합계 25만원 과다(고액 → 자동 수정 제외)")
        elif kind == "YE-12":
            b.res_row(no)["settle_tax"] -= 50000
            b.note(no, "정산결과", "YE-12", "차감징수세액 = 결정세액 − 기납부세액 과 5만원 차이")
        elif kind == "YE-13":
            b.emp_row(no)["hire_date"] = "2023-13-01"
            b.note(no, "직원정보", "YE-13", "입사일 '2023-13-01' 날짜 형식 오류")
        elif kind == "YE-13r":
            e = b.emp_row(no)
            e["rrn"] = e["rrn"][:-1]
            b.dep_row(no, "0")["rrn"] = e["rrn"]
            b.note(no, "직원정보·부양가족", "YE-13", "주민등록번호 12자리(형식 오류, 본인 행 2곳)")
        elif kind == "YE-15":
            b.emp_row(no)["leave_date"] = "2025-11-30"
            b.note(no, "직원정보", "YE-15", "퇴사일 2025-11-30(귀속연도 이전 퇴사자 포함)")
    b.key.sort()
    return b


# ── 04 전년도 ────────────────────────────────────────────────
def build_prior_year():
    b = YearBuilder("C001", seed=2025, tax_year=2025)
    for i in range(1, 16):
        clean_employee(b, f"E{i:03d}")
    b.res.clear()
    b.prior.clear()
    b.dependent("E004", "1", b.name(), 1953, income=1300000)
    b.note("E004", "부양가족", "YE-01", "부모 소득 130만원인데 기본공제 Y")
    b.ded_row("E009", "INS").update({"spent": 1200000, "base": 1200000, "amount": 144000})
    b.note("E009", "공제내역", "YE-09", "2026 한도(14.4만원)를 2025 문서에 적용 → 2025 한도 12만원 초과")
    for i in range(1, 16):
        b.settle(f"E{i:03d}", b.rng.randrange(30000000, 80000001, 100000),
                 prepaid_delta=b.rng.randrange(-300000, 300001, 1000), prior_ratio=b.rng.uniform(0.9, 1.1))
    return b


# ── 05·06 양식 오류 ──────────────────────────────────────────
def save_broken(path, drop_sheet=None, drop_headers=()):
    b = YearBuilder("C003", seed=3006)
    for i in range(1, 6):
        clean_employee(b, f"X{i:03d}")
    b.save(path)
    from openpyxl import load_workbook
    wb = load_workbook(path)
    if drop_sheet:
        del wb[drop_sheet]
    for sheet, header in drop_headers:
        ws = wb[sheet]
        for c in ws[1]:
            if c.value == header:
                ws.delete_cols(c.column)
                break
    wb.save(path)


FILES = [
    # 파일명, 빌더, 고객사, 귀속연도, ESRM 요청 번호, 용도
    ("01_정상_마바테크_C003_2026.xlsx", build_clean, "C003 마바테크(가상)", 2026, "SR-2026-000105",
     "오류 0건 기대. 검사가 정상 파일을 오탐하지 않는지 확인"),
    ("02_규칙별오류_마바테크_C003_2026.xlsx", build_rule_by_rule, "C003 마바테크(가상)", 2026, "SR-2026-000105",
     "YE-01~20 규칙별로 1명씩 오류. 카드·빨간 칸·자동 수정·세액 연쇄 재계산 확인(01을 먼저 올렸다면 같은 문서의 새 판으로 들어감)"),
    ("03_대용량_사아유통_C004_2026.xlsx", build_large, "C004 사아유통(가상)", 2026, "SR-2026-000107",
     "300명 + 무작위 24건. 화면 속도·목록·정렬 확인"),
    ("04_전년도_가나상사_C001_2025.xlsx", build_prior_year, "C001 가나상사(가상)", 2025, "SR-2026-000109",
     "2025 귀속 기준값으로 검사되는지 확인"),
]


def write_answer_key(path, built):
    wb = Workbook()
    ws = wb.active
    ws.title = "파일 안내"
    head = ["파일", "고객사", "귀속연도", "ESRM 요청 번호", "직원 수", "주입 건수", "용도"]
    ws.append(head)
    for name, b, client, ty, req, purpose in built:
        n_err = sum(1 for k in b.key if k[2] != "-") if b else "-"
        ws.append([name, client, ty, req, len(b.emp) if b else 5, n_err, purpose])
    ws.append(["05_양식오류_시트누락.xlsx", "C003 마바테크(가상)", 2026, "SR-2026-000105", 5, "-",
               "'전년결과' 시트 없음 → '양식이 맞지 않아 열 수 없습니다' 메시지 확인"])
    ws.append(["06_양식오류_헤더누락.xlsx", "C003 마바테크(가상)", 2026, "SR-2026-000105", 5, "-",
               "직원정보 '주민등록번호'·공제내역 '사번' 헤더 없음 → 양식 오류 메시지 확인"])
    ws2 = wb.create_sheet("주입 오류 목록")
    ws2.append(["파일", "사번", "시트", "규칙", "설명"])
    for name, b, *_ in built:
        for no, sheet, rule, desc in b.key:
            ws2.append([name, no, sheet, rule, desc])
    for sh in (ws, ws2):
        for c in sh[1]:
            c.font = Font(bold=True)
            c.fill = PatternFill("solid", fgColor="DDEBF7")
        for col, w in zip("ABCDEFG", (40, 22, 10, 18, 10, 10, 60)):
            sh.column_dimensions[col].width = w
    ws2.column_dimensions["E"].width = 70
    wb.save(path)


def build_all(out_dir=OUT_DIR):
    out_dir.mkdir(parents=True, exist_ok=True)
    built = []
    for name, fn, client, ty, req, purpose in FILES:
        b = fn()
        b.save(out_dir / name)
        built.append((name, b, client, ty, req, purpose))
    save_broken(out_dir / "05_양식오류_시트누락.xlsx", drop_sheet="전년결과")
    save_broken(out_dir / "06_양식오류_헤더누락.xlsx", drop_headers=(("직원정보", "주민등록번호"), ("공제내역", "사번")))
    write_answer_key(out_dir / "가상자료_정답표.xlsx", built)
    return built


if __name__ == "__main__":
    build_all()
    for p in sorted(OUT_DIR.glob("*.xlsx")):
        print("생성:", p.relative_to(BASE))
