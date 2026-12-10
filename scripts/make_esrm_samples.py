"""ESRM 요청별 가상 엑셀 묶음: samples/ESRM요청별/ 에 '업로드할 수 있는 요청마다 파일 하나'를 만든다(가상 직원·가상 주민번호, 결정적).

파일 이름이 곧 ESRM 요청이다:  {요청번호}_{고객사}_{귀속연도}_{요청 종류}.xlsx
작업 화면에서 같은 번호의 요청을 고르고 그 파일을 올리면 고객사 코드·귀속연도가 요청과 맞는다.
내용은 scripts/make_sample_xlsx.py 의 빌더와 같다(카타건설 C006 만 새로 만든다). 기존 samples/*.xlsx 는 건드리지 않는다.

  업로드 대상이 아닌 요청: SR-2026-000102·000108(취소), SR-2026-000106(문의), SR-2025-*(완료)

실행:  .\\.venv\\Scripts\\python.exe scripts\\make_esrm_samples.py
"""
import json
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from config.settings import SAMPLE_XLSX_DIR, SEED_DIR  # noqa: E402
from scripts import make_sample_xlsx as mk  # noqa: E402

OUT_DIR = SAMPLE_XLSX_DIR / "ESRM요청별"


def build_demo_c001():
    """시연용 가나상사 2026(8명): 지금 기준으로는 대부분 맞게 계산된 파일.
    기준이 바뀌면 다시 봐야 하는 직원이 들어 있다(장애인 추가공제 2명, 자녀세액공제 3명).
    올리자마자 잡히는 오류는 2건만: 작년 보험료 한도가 남은 행(YE-08), 소득 요건을 넘는 부모 기본공제(YE-01)."""
    b = mk.Builder("C001", seed=1101)
    plan = [  # 사번, 이름, 출생, 여성, 총급여
        ("E001", "김하늘", 1984, False, 52000000),
        ("E002", "이도윤", 1979, True, 61000000),
        ("E003", "박서연", 1982, True, 58000000),
        ("E004", "최지호", 1988, False, 47000000),
        ("E005", "정예린", 1986, True, 66000000),
        ("E006", "강민준", 1990, False, 43000000),
        ("E007", "조수아", 1975, True, 72000000),
        ("E008", "윤시우", 1992, False, 39000000),
    ]
    for no, name, by, fem, gross in plan:
        b.employee(no, name, by, female=fem)
        b.deduction(no, "INS", 1000000)
        b.deduction(no, "CARD", 6000000)
        if no == "E002":                                   # 장애인 부모(추가공제)
            b.dependent(no, "1", "가상부모가", 1950, disabled="Y", senior="Y")
        if no == "E003":                                   # 장애인 자녀 1명(추가공제 + 자녀세액공제)
            b.dependent(no, "4", "가상자녀나", 2014, disabled="Y")
        if no == "E004":                                   # 자녀 1명
            b.dependent(no, "4", "가상자녀다", 2016)
        if no == "E005":                                   # 자녀 2명
            b.dependent(no, "4", "가상자녀라", 2013, female=True)
            b.dependent(no, "4", "가상자녀마", 2017)
        if no == "E006":                                   # YE-08 작년 보험료 한도(12만원)가 남음
            ins = next(d for d in b.ded if d["emp_no"] == no and d["item"] == "INS")
            ins.update({"applied_cap": 120000, "applied_year": 2025})
        if no == "E007":                                   # YE-01 부모 소득 200만원(소득 요건 초과)인데 기본공제
            b.dependent(no, "1", "가상부모바", 1951, income=2000000)
        if no == "E008":
            b.dependent(no, "3", "가상배우자", 1993, female=True)
        b.settle(no, gross)
    return b

# 요청 번호 → (빌더, 이 파일로 확인할 것, 올리는 순서 메모)
PLAN = {
    "SR-2026-000101": (build_demo_c001, "시연용 8명: 올리면 오류 2건(작년 보험료 한도 잔존·부모 소득 요건). "
                                        "장애인 추가공제(2명)·자녀세액공제(3명) 대상이 있어 기준이 바뀌면 다시 볼 항목이 생김",
                       "시연 샘플 넣기에서 자동으로 올라감"),
    "SR-2026-000103": (mk.build_c002, "8명, 오류 거의 없음(정상 파일에 가까움)", ""),
    "SR-2026-000104": (mk.build_c002_resubmit, "재검수 재제출: 신규 입사자 1명, 새 오류 3건",
                       "먼저 SR-2026-000103 파일을 올려 검수 문서가 있어야 함(재검수는 다음 회차)"),
    "SR-2026-000105": (lambda: mk.build_main("C003", seed=303, name_offset=9), "20명, 101번과 같은 오류 유형(다른 직원·금액)", ""),
    "SR-2026-000107": (mk.build_c004, "12명, 부모 소득요건 기준이 바뀌면 다시 봐야 하는 직원 포함", ""),
    "SR-2026-000109": (mk.build_c001_2025, "2025 귀속 경정: 2025 기준으로 검사", ""),
    "SR-2026-000110": (mk.build_c005, "10명, 고객사·임직원 확인이 필요한 오류(문의 흐름)", ""),
    "SR-2026-000111": (lambda: mk.build_main("C006", seed=611, name_offset=17), "20명, 101번과 같은 오류 유형(카타건설 고유 직원·금액)", ""),
}
SKIPPED = {"취소": "올릴 수 없음(취소된 요청)", "문의": "검수 문서를 만들지 않는 요청", "완료": "이미 끝난 요청"}


def _requests():
    return json.loads((SEED_DIR / "esrm_mock_requests.json").read_text(encoding="utf-8"))["requests"]


def _kind(r):
    t = r["request_type"].replace("연말정산 ", "")
    return t.replace("(전년 경정)", "_전년경정").replace(" ", "")


def file_name(r):
    return f"{r['request_no']}_{r['client_name'].replace('(가상)', '')}_{r['tax_year']}_{_kind(r)}.xlsx"


def build_all(out_dir=OUT_DIR):
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.xlsx"):
        old.unlink()
    reqs = _requests()
    made, guide = [], []
    for r in reqs:
        if r["request_no"] in PLAN:
            fn, what, note = PLAN[r["request_no"]]
            b = fn()
            assert b.client == r["client_code"] and b.ty == r["tax_year"], (r["request_no"], b.client, b.ty)
            path = out_dir / file_name(r)
            b.save(path)
            made.append(path)
            guide.append([r["request_no"], r["client_code"], r["client_name"], r["tax_year"], r["request_type"], r["status"],
                          path.name, what, note])
        else:
            why = next((v for k, v in SKIPPED.items() if k in r["status"] or k in r["request_type"]), "업로드 대상 아님")
            guide.append([r["request_no"], r["client_code"], r["client_name"], r["tax_year"], r["request_type"], r["status"],
                          "-", why, ""])
    _write_guide(out_dir / "00_ESRM요청_파일_안내.xlsx", guide)
    return made


def _write_guide(path, guide):
    wb = Workbook()
    ws = wb.active
    ws.title = "요청별 파일"
    ws.append(["ESRM 요청 번호", "고객사 코드", "고객사", "귀속연도", "요청 종류", "요청 상태", "올릴 파일", "이 파일로 확인할 것", "순서 메모"])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1D2452")
    for row in guide:
        ws.append(row)
    for col, w in zip("ABCDEFGHI", (17, 11, 15, 9, 24, 9, 46, 52, 48)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    wb.save(path)


if __name__ == "__main__":
    for p in build_all():
        print("생성:", p.relative_to(BASE))
