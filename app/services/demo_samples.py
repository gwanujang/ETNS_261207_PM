"""급한 순서 시연용 추가 샘플(가상): 가상 요청 2건, 담당자 배정, 문서 5건.

고객사·귀속연도에 문서가 이미 있으면 그 단계는 건너뛴다(중복 문서를 만들지 않음). 업무 기준일(sample_clock)은 바꾸지 않고,
기록 시각만 가상 시각으로 남긴다. 관리 > 시연 샘플 화면과 scripts/load_demo_samples.py 가 함께 쓴다.

  가나상사 2026 검수   → 시연 파일(장애인·자녀 공제 대상 포함) 업로드 · 검사 → 기준이 바뀌면 다시 볼 항목이 생기는 문서
  자차식품 2026 검수   → 고객사(또는 임직원) 확인 요청 · 회신 도착(반영 전)
  사아유통 2026 검수   → 변경 전 기준으로 검사 · 예외 승인 · 마감 → 소득요건 기준 변경으로 정정 검토 대상
  가나상사 2025 경정   → 2025 기준으로 검사, 일부 수정
  다라물산 재검수      → 마감된 검수 문서를 마감 해제하고 재제출 파일을 같은 문서의 다음 판으로
  카타건설 2026 검수   → 빈 양식만 연 상태(검수 전)
"""
import json
from datetime import datetime

from app import db as dbm
from app.db import one, rows, set_clock
from app.services import documents, followup, impact, issues, workspace
from app.services.fixing import fixer
from app.services.inspection import engine
from config.settings import SAMPLE_XLSX_DIR, SEED_DIR

OPERATOR, OPERATOR2, ADMIN = "담당자", "담당자2", "관리자"
NEW_REQUESTS = ("SR-2026-000110", "SR-2026-000111")
DEMO_C001 = SAMPLE_XLSX_DIR / "ESRM요청별" / "SR-2026-000101_가나상사_2026_검수.xlsx"
ASSIGN = {"operator": "C005", "operator2": "C006"}


def at(when):
    set_clock(datetime.strptime(when, "%Y-%m-%d %H:%M"))


def commit(conn):
    conn.commit()
    dbm.flush_files(conn)        # Postgres: 새로 만든 저장 파일을 DB(file_blobs)에 올린다


def fixable(conn, run_id, limit):
    out = []
    for f in rows(conn, "SELECT * FROM findings WHERE run_id=? AND status='pending' AND suggested_value IS NOT NULL ORDER BY seq",
                  (run_id,)):
        if "eligibility" in dbm.loads(f["auto_excluded_reasons"], []):
            continue
        out.append(f["id"])
    return out[:limit]


def has_doc(conn, client, year):
    return documents.document_for(conn, client, year) is not None


def doc_of(conn, client, year):
    return documents.document_for(conn, client, year)


def plan(conn):
    steps = []
    reqs = {r["request_no"]: r for r in json.loads((SEED_DIR / "esrm_mock_requests.json").read_text(encoding="utf-8"))["requests"]}
    for no in NEW_REQUESTS:
        if not one(conn, "SELECT 1 FROM esrm_mock_requests WHERE request_no=?", (no,)):
            steps.append(("request", no, reqs[no]))
    for user, client in ASSIGN.items():
        if not one(conn, "SELECT 1 FROM users WHERE username=?", (user,)):
            user = "operator"                          # 그 담당자가 없는 환경이면 기본 담당자에게
        u = one(conn, "SELECT id FROM users WHERE username=?", (user,))
        if u and not one(conn, "SELECT 1 FROM user_clients WHERE user_id=? AND client_code=?", (u["id"], client)):
            steps.append(("assign", user, client))
    if not one(conn, "SELECT 1 FROM documents WHERE original_name=?", (DEMO_C001.name,)):   # 예전 C001 문서가 있어도 시연 파일은 넣는다
        steps.append(("c001_2026", "가나상사 2026 검수: 시연 파일 업로드 · 검사(장애인·자녀 공제 대상 포함)", None))
    if not has_doc(conn, "C005", 2026):
        steps.append(("c005", "자차식품 2026 검수: 업로드 · 고객사 확인 요청 · 회신 도착", None))
    if not has_doc(conn, "C004", 2026):
        steps.append(("c004", "사아유통 2026 검수: 변경 전 기준 검사 · 예외 승인 · 마감 → 정정 검토 대상", None))
    if not has_doc(conn, "C001", 2025):
        steps.append(("c001_2025", "가나상사 2025 귀속 경정 검수: 업로드 · 일부 수정", None))
    d2 = doc_of(conn, "C002", 2026)
    if d2 and not one(conn, "SELECT 1 FROM documents WHERE id=? AND latest_request_no='SR-2026-000104'", (d2["id"],)):
        steps.append(("c002_round2", f"다라물산 재검수: 문서 #{d2['id']} 마감 해제 → 재제출 파일을 다음 판으로", None))
    if not has_doc(conn, "C006", 2026):
        steps.append(("c006", "카타건설 2026 검수: 빈 양식(검수 전)", None))
    return steps


def describe(steps):
    names = {"request": "가상 요청 추가", "assign": "담당자 배정"}
    return [f"{names.get(k, '문서')}: {a}{' → ' + b if k == 'assign' else ''}" for k, a, b in steps]


def apply(conn, steps):
    """plan() 결과를 넣는다. 끝나면(실패해도) 기록 시계를 되돌린다. → 처리 결과 문장 목록"""
    log = []
    try:
        _apply(conn, steps, log)
    finally:
        set_clock(None)
    return log


def _apply(conn, steps, log):
    for kind, a, b in steps:
        if kind == "request":
            conn.execute("INSERT INTO esrm_mock_requests(request_no, client_code, client_name, request_type, requested_at, requester, "
                         "assignee, status, due_date, tax_year) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (b["request_no"], b["client_code"], b["client_name"], b["request_type"], b["requested_at"], b["requester"],
                          b["assignee"], b["status"], b["due_date"], b["tax_year"]))
        elif kind == "assign":
            u = one(conn, "SELECT id FROM users WHERE username=?", (a,))
            conn.execute("INSERT INTO user_clients(user_id, client_code, granted_by, granted_at) VALUES (?,?,?,?)",
                         (u["id"], b, "system(샘플)", dbm.now_str()))
        commit(conn)
    kinds = {k for k, _a, _b in steps}

    if "c001_2026" in kinds:
        at("2026-12-08 09:20")
        f = DEMO_C001
        doc = documents.save_upload(conn, f.name, f.read_bytes(), "SR-2026-000101", 2026, OPERATOR)
        engine.run_inspection(conn, doc["id"], OPERATOR)
        workspace.state(conn, doc, OPERATOR)
        commit(conn)
        log.append(f"가나상사 2026: 문서 #{doc['id']}")

    if "c005" in kinds:
        at("2026-12-09 10:30")
        doc = documents.save_upload(conn, "연말정산_C005_2026.xlsx", (SAMPLE_XLSX_DIR / "연말정산_C005_2026.xlsx").read_bytes(),
                                    "SR-2026-000110", 2026, OPERATOR)
        run = engine.run_inspection(conn, doc["id"], OPERATOR)
        st = workspace.state(conn, doc, OPERATOR)
        commit(conn)
        ids = fixable(conn, run["id"], 1)
        if ids:
            fixer.apply_fixes(conn, run["id"], ids, "confirm", OPERATOR)
            commit(conn)
        st = workspace.state(conn, doc, OPERATOR)
        pick = lambda owner: next((x for x in st["findings"] if x.get("issue") and x["issue"]["owner"] == owner
                                   and x["issue"]["status"] == "open"), None)
        f = pick("client") or pick("employee")
        if f:
            at("2026-12-10 11:00")
            dr = followup.draft(conn, doc, f["issue"]["id"])
            r = followup.create(conn, doc, [x["id"] for x in dr["issues"]], dr["body"], "2026-12-20", "esrm_mock", OPERATOR)
            commit(conn)
            at("2026-12-12 09:10")
            followup.reply(conn, doc, r["id"], "고객사 확인: 중복 등록된 부모는 한 직원만 기본공제(가상)", OPERATOR)
            commit(conn)
        log.append(f"자차식품: 문서 #{doc['id']}")

    if "c004" in kinds:
        # 마감 당시 기준 = 2026 첫 기준, 지금 기준 = 활성 기준(부모 소득요건 150만원 반영). 같으면 정정 검토는 생기지 않는다
        old = one(conn, "SELECT * FROM rule_set_versions WHERE tax_year=2026 ORDER BY id LIMIT 1")
        new = one(conn, "SELECT * FROM rule_set_versions WHERE tax_year=2026 AND status='active' ORDER BY id DESC LIMIT 1")
        at("2026-11-28 14:00")
        doc = documents.save_upload(conn, "연말정산_C004_2026.xlsx", (SAMPLE_XLSX_DIR / "연말정산_C004_2026.xlsx").read_bytes(),
                                    "SR-2026-000107", 2026, OPERATOR2)
        run = engine.run_inspection(conn, doc["id"], OPERATOR2, version_id=old["id"])   # 소득요건 기준 변경 전 기준
        commit(conn)
        ids = fixable(conn, run["id"], 6)
        if ids:
            at("2026-11-28 14:30")
            fixer.apply_fixes(conn, run["id"], ids, "confirm", OPERATOR2)
            commit(conn)
        at("2026-12-01 16:00")
        st = workspace.state(conn, doc, OPERATOR2)
        left = [x["issue"]["id"] for x in st["findings"] if x.get("issue") and x["issue"]["status"] in ("open", "in_review")]
        for iid in left:
            issues.transition(conn, doc["id"], iid, "admin_review", OPERATOR2, "고객사 확인 자료로 현행 유지 요청(가상)")
        at("2026-12-01 17:00")
        for iid in left:
            issues.transition(conn, doc["id"], iid, "accepted", ADMIN, "고객사 확인 자료 확인, 예외 승인(가상)", is_admin=True)
        impact.close_document(conn, documents.document_for(conn, "C004", 2026), OPERATOR2, force=True)
        commit(conn)
        at("2026-12-06 11:05")
        d = documents.document_for(conn, "C004", 2026)
        changed = False
        if new and new["id"] != old["id"]:
            prev = one(conn, "SELECT * FROM inspection_runs WHERE document_id=? AND rule_set_version_id=? ORDER BY id DESC",
                       (d["id"], old["id"]))
            _diff, changed = impact.check_closed(conn, d, prev, new, ["YE-01"], "system(기준 반영)")
            commit(conn)
        log.append(f"사아유통: 문서 #{d['id']} · 마감 · 정정 검토 {'생성' if changed else '변화 없음'}")

    if "c001_2025" in kinds:
        at("2026-12-10 15:00")
        doc = documents.save_upload(conn, "연말정산_C001_2025.xlsx", (SAMPLE_XLSX_DIR / "연말정산_C001_2025.xlsx").read_bytes(),
                                    "SR-2026-000109", 2025, OPERATOR)
        run = engine.run_inspection(conn, doc["id"], OPERATOR)
        workspace.state(conn, doc, OPERATOR)
        commit(conn)
        ids = fixable(conn, run["id"], 2)
        if ids:
            fixer.apply_fixes(conn, run["id"], ids, "confirm", OPERATOR)
            commit(conn)
        log.append(f"가나상사 2025 경정: 문서 #{doc['id']}")

    if "c002_round2" in kinds:
        d2 = documents.document_for(conn, "C002", 2026)
        at("2026-12-11 09:30")
        if d2["closed_at"]:
            impact.reopen_document(conn, d2, ADMIN, "고객사 재검수 요청(SR-2026-000104)")
            commit(conn)
        d2 = documents.document_for(conn, "C002", 2026)
        r = documents.add_version(conn, d2, "연말정산_C002_2026_재제출.xlsx",
                                  (SAMPLE_XLSX_DIR / "연말정산_C002_2026_재제출.xlsx").read_bytes(), OPERATOR,
                                  request_no="SR-2026-000104")
        workspace.recheck(conn, d2, OPERATOR)
        commit(conn)
        log.append(f"다라물산 재검수: 문서 #{d2['id']} v{r['version']}")

    if "c006" in kinds:
        at("2026-12-12 10:00")
        doc = workspace.create_blank(conn, "SR-2026-000111", 2026, OPERATOR2)
        commit(conn)
        log.append(f"카타건설: 문서 #{doc['id']} (빈 양식)")

    set_clock(None)
    for client, year in (("C005", 2026), ("C004", 2026), ("C001", 2025), ("C002", 2026), ("C006", 2026)):   # 작업 화면 요약 갱신
        d = documents.document_for(conn, client, year)
        if d:
            workspace.state(conn, d)
    commit(conn)
