"""시연용 과거 이력 만들기(전부 가상 데이터).

DB를 새로 만들고, 2025년 말부터 오늘까지 실제로 사용한 것처럼 날짜를 앞당겨 가며 기록을 쌓는다.
  - 개정 수집(여러 시점) → 단계 전환·알림 이력
  - 문서 업로드·검수, 확인 후 수정, 건너뛰기, 되돌리기, 자동 수정
  - 개정 확정 → 변경안 → 회귀 테스트 차단 → 의도된 변경 표시 → 반영 → 영향 문서 재검수
  - 샘플값 일부 검증 처리
  - 위 과정의 ESRM 이력
  - (v2.2) 담당자 2명이 각자 다른 고객사(담당자: C001·C002 / 담당자2: C003·C004)를 맡아
    임직원 보완 요청·고객사 확인 요청·회신·기한 초과·관리자 검토·문서 마감이 섞인 상태

사용:  python scripts/seed_demo.py      (기존 DB·업로드 파일을 지우고 다시 만듦)
"""
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app import db as dbm  # noqa: E402
from app.db import connect, loads, rows, set_clock  # noqa: E402
from app.services import documents, followup, impact, issues, settings_service, tracker, workspace  # noqa: E402
from app.services.fixing import fixer  # noqa: E402
from app.services.inspection import engine  # noqa: E402
from app.services.ruleset import proposals, versions  # noqa: E402
from config.settings import DB_PATH, SAMPLE_XLSX_DIR  # noqa: E402

OPERATOR, OPERATOR2, ADMIN = "담당자", "담당자2", "관리자"


def at(conn, when):
    """시연 시계를 맞춘다: 기록 시각(now)과 업무 기준일(샘플 시계)을 함께."""
    dt = datetime.strptime(when, "%Y-%m-%d %H:%M")
    set_clock(dt)
    settings_service.set_value(conn, "sample_clock", dt.strftime("%Y-%m-%d"), "system")
    conn.commit()
    print(" ", when, end=" · ")


def collect(conn):
    s = tracker.collect(conn, "system(스케줄러)")
    conn.commit()
    print(f"개정 수집: 새 이벤트 {s['new_events']}, 단계 변경 {len(s['transitions'])}")


def upload(conn, filename, request_no, actor=OPERATOR):
    path = Path(SAMPLE_XLSX_DIR) / filename
    doc = documents.save_upload(conn, filename, path.read_bytes(), request_no, 2026, actor)
    run = engine.run_inspection(conn, doc["id"], actor)
    conn.commit()
    print(f"업로드·검수 {filename} → 오류 {run['finding_count']}건 ({run['run_code']})")
    return run


def fixable(conn, run_id, limit, grades=("high", "medium", "low")):
    out = []
    for f in rows(conn, "SELECT * FROM findings WHERE run_id=? AND status='pending' AND suggested_value IS NOT NULL ORDER BY seq", (run_id,)):
        if "eligibility" in loads(f["auto_excluded_reasons"], []) or f["confidence_grade"] not in grades:
            continue
        out.append(f["id"])
    return out[:limit]


def approve_with_retry(conn, pid, actor):
    """승인 → 회귀 실패로 차단되면 실패 케이스를 '의도된 변경'으로 표시하고 다시 승인."""
    p = proposals.get(conn, pid)
    for d in p["diff_obj"]:
        if d["include"]:
            d["checked"] = True
            d["source_ref"] = d["source_ref"] or "소득세법 제50조(가상 샘플)"
    proposals.update(conn, pid, [{"index": i, **{k: d[k] for k in ("include", "checked", "source_ref", "source_url")}}
                                 for i, d in enumerate(p["diff_obj"])], [], actor)
    result = proposals.approve(conn, pid, actor)
    conn.commit()
    print(f"변경안 #{pid} 승인 → {result['status']}", end="")
    if result["status"] != "applied":
        run = proposals.get(conn, pid)["runs"][0]
        keys = [f["key"] for f in loads(run["failures"], []) if f.get("kind") != "spec"]
        print(f" (회귀 실패 {len(keys)}건)")
        return keys
    rs = result.get("reinspect") or {}
    print(f" · 재검수 {rs.get('documents', 0)}건, 결과 변경 {rs.get('changed_documents', 0)}건")
    return []


def _doc(conn, request_no):
    return rows(conn, "SELECT * FROM documents WHERE esrm_request_no=? ORDER BY id DESC", (request_no,))[0]


def _open_issue(st, owner, used, rule=None):
    for f in st["findings"]:
        i = f["issue"]
        if i["owner"] == owner and i["status"] == "open" and i["id"] not in used and (rule is None or f["rule_id"] == rule):
            used.add(i["id"])
            return f
    return None


def _request(conn, d, f, due, channel, actor):
    dr = followup.draft(conn, d, f["issue"]["id"])
    r = followup.create(conn, d, [x["id"] for x in dr["issues"]], dr["body"], due, channel, actor)
    conn.commit()
    print(f"{r['request_no']} {dr['target_label']} 요청({len(dr['issues'])}건, 기한 {due})")
    return r


def requests_and_replies(conn):
    """작업 화면에서 처리 주체별로 일한 흔적(요청·회신·기한 초과·관리자 검토·마감). 시계는 앞으로만 간다."""
    d1, d2, d3 = _doc(conn, "SR-2026-000101"), _doc(conn, "SR-2026-000103"), _doc(conn, "SR-2026-000105")
    at(conn, "2026-12-07 10:00")
    st1 = workspace.state(conn, d1, OPERATOR)
    st3 = workspace.state(conn, d3, OPERATOR2)
    conn.commit()
    used1, used3 = set(), set()
    e1 = _open_issue(st1, "employee", used1, "YE-02")
    e2 = _open_issue(st1, "employee", used1)
    c1 = _open_issue(st1, "client", used1)
    o1 = next((f for f in st1["findings"] if f["issue"]["owner"] == "operator" and f["issue"]["status"] == "open"
               and not f["auto_ok"]), None)
    e3 = _open_issue(st3, "employee", used3)
    c3 = _open_issue(st3, "client", used3)

    # 담당자(C001): 임직원 보완 요청 2건(하나는 곧 기한이 지남), 고객사 확인 요청, 관리자 검토 요청
    at(conn, "2026-12-07 10:20")
    r1 = _request(conn, d1, e1, "2026-12-11", "manual", OPERATOR) if e1 else None
    at(conn, "2026-12-07 10:35")
    if e2:
        _request(conn, d1, e2, "2026-12-08", "manual", OPERATOR)          # 회신 없이 기한 지남
    at(conn, "2026-12-07 11:00")
    if c1:
        _request(conn, d1, c1, "2026-12-14", "esrm_mock", OPERATOR)
    if o1:
        issues.transition(conn, d1["id"], o1["issue"]["id"], "admin_review", OPERATOR, "공제 판단 근거 확인 필요(가상)")
        conn.commit()
        print("관리자 검토 요청 1건")

    # 담당자2(C003): 임직원 요청(기한 지남), 고객사 요청 → 회신(반영 필요 상태로 둠)
    at(conn, "2026-12-07 14:00")
    if e3:
        _request(conn, d3, e3, "2026-12-08", "manual", OPERATOR2)
    r3 = _request(conn, d3, c3, "2026-12-10", "esrm_mock", OPERATOR2) if c3 else None

    # 12/8: 회신 도착 → 담당자는 회신대로 고쳐 재검수로 해결 확인, 담당자2는 반영 전
    at(conn, "2026-12-08 09:30")
    if r3:
        followup.reply(conn, d3, r3["id"], "고객사 확인: 중복 공제 대상자는 한 곳에서만 공제(가상)", OPERATOR2)
        conn.commit()
        print("고객사 회신 등록(담당자2, 반영 필요)")
    if r1:
        at(conn, "2026-12-08 10:10")
        followup.reply(conn, d1, r1["id"], "부양가족 총급여 0원(퇴사) 확인 자료 회신(가상)", OPERATOR)
        conn.commit()
        at(conn, "2026-12-08 10:25")
        workspace.apply_edits(conn, d1, [{"sheet_key": "dependents", "row": e1["row"], "col_key": "wage", "value": 0}],
                              "manual_edited", OPERATOR)
        workspace.state(conn, d1, OPERATOR)
        conn.commit()
        print("임직원 회신 → 회신대로 수정 → 재검수에서 해결 확인")

    # 오류 없는 C002 문서는 마감
    at(conn, "2026-12-08 17:00")
    workspace.state(conn, d2, OPERATOR)
    impact.close_document(conn, d2, OPERATOR)
    conn.commit()
    print(f"{d2['original_name']}({d2['esrm_request_no']}) 마감")


def more_samples(conn):
    """급한 순서를 고루 보여 주는 추가 시연(고객사·귀속연도마다 문서 하나): 회신 도착, 전년 경정, 재검수 회차, 검수 전."""
    # 자차식품: 고객사에 중복 공제 확인 요청 → 회신 도착(반영 전)
    d5 = _doc(conn, "SR-2026-000110")
    at(conn, "2026-12-08 17:20")
    st5 = workspace.state(conn, d5, OPERATOR)
    conn.commit()
    c5 = _open_issue(st5, "client", set()) or _open_issue(st5, "employee", set())
    r5 = _request(conn, d5, c5, "2026-12-15", "esrm_mock", OPERATOR) if c5 else None
    # 가나상사 2025 귀속 경정 검수: 2025 기준으로 검사, 일부 처리
    at(conn, "2026-12-08 17:40")
    doc = documents.save_upload(conn, "연말정산_C001_2025.xlsx", (SAMPLE_XLSX_DIR / "연말정산_C001_2025.xlsx").read_bytes(),
                                "SR-2026-000109", 2025, OPERATOR)
    run = engine.run_inspection(conn, doc["id"], OPERATOR)
    workspace.state(conn, doc, OPERATOR)
    conn.commit()
    ids = fixable(conn, run["id"], 2)
    if ids:
        fixer.apply_fixes(conn, run["id"], ids, "confirm", OPERATOR)
        conn.commit()
    print(f"가나상사 2025 귀속 경정 검수 업로드 · 수정 {len(ids)}건")
    at(conn, "2026-12-09 08:40")
    if r5:
        followup.reply(conn, d5, r5["id"], "고객사 확인: 중복 등록된 부모는 한 직원만 기본공제(가상)", OPERATOR)
        conn.commit()
        print("자차식품 고객사 회신 도착(반영 전)")
    # 다라물산: 마감 다음 날 재검수 요청(SR-2026-000104) → 관리자 마감 해제 → 재제출 파일을 같은 문서의 2회차로
    d2 = _doc(conn, "SR-2026-000103")
    at(conn, "2026-12-09 09:30")
    impact.reopen_document(conn, d2, ADMIN, "고객사 재검수 요청(SR-2026-000104)")
    conn.commit()
    d2 = _doc(conn, "SR-2026-000103")
    r = documents.add_version(conn, d2, "연말정산_C002_2026_재제출.xlsx",
                              (SAMPLE_XLSX_DIR / "연말정산_C002_2026_재제출.xlsx").read_bytes(), OPERATOR, request_no="SR-2026-000104")
    workspace.recheck(conn, d2, OPERATOR)
    conn.commit()
    print(f"다라물산 재검수: 마감 해제 후 재제출 파일을 v{r['version']}로 넣고 다시 검사")
    # 카타건설: 어제 들어온 검수 요청, 빈 양식만 열어 둠(검수 전)
    at(conn, "2026-12-09 09:50")
    workspace.create_blank(conn, "SR-2026-000111", 2026, OPERATOR2)
    conn.commit()
    print("카타건설 빈 양식 열기(검수 전)")


def main():
    from scripts.init_db import main as init_main
    init_main(reset=True)
    conn = connect(DB_PATH)
    print("과거 이력 생성(가상):")

    # ── 2025년: 지난 개정 흐름 ──────────────────────────────
    for when in ("2024-12-12 09:00", "2025-01-02 09:00", "2025-10-02 09:00", "2025-12-03 09:00", "2025-12-26 09:00"):
        at(conn, when)
        collect(conn)

    # ── 2026년 하반기: 새 개정 감지 ─────────────────────────
    for when in ("2026-09-02 09:00", "2026-10-16 09:00", "2026-11-03 09:00"):
        at(conn, when)
        collect(conn)

    # ── 11월: 첫 검수와 수정 ───────────────────────────────
    at(conn, "2026-11-10 10:05")
    run1 = upload(conn, "연말정산_C001_2026.xlsx", "SR-2026-000101")
    at(conn, "2026-11-10 11:20")
    ids = fixable(conn, run1["id"], 6)
    r = fixer.apply_fixes(conn, run1["id"], ids, "confirm", OPERATOR)
    conn.commit()
    print(f"확인 후 수정 {len(r['applied'])}건")
    at(conn, "2026-11-10 11:32")
    skip_ids = [f["id"] for f in rows(conn, "SELECT id FROM findings WHERE run_id=? AND status='pending' ORDER BY seq", (run1["id"],))][:2]
    fixer.skip(conn, run1["id"], skip_ids, OPERATOR)
    conn.commit()
    print(f"건너뜀 {len(skip_ids)}건")
    at(conn, "2026-11-12 14:10")
    ch = rows(conn, "SELECT id FROM change_log WHERE document_id=? AND method<>'revert' ORDER BY id", (run1["document_id"],))
    if ch:
        fixer.revert_change(conn, ch[-1]["id"], OPERATOR)
        conn.commit()
        print("수정 1건 되돌림(고객사 확인 결과 원래 값이 맞음)")

    at(conn, "2026-11-18 09:00")
    collect(conn)
    at(conn, "2026-11-17 16:20")
    upload(conn, "연말정산_C002_2026.xlsx", "SR-2026-000103")  # 오류 없는 깨끗한 파일
    at(conn, "2026-11-18 10:40")
    settings_service.set_value(conn, "fix_mode", "auto", OPERATOR)
    run2 = upload(conn, "연말정산_C003_2026.xlsx", "SR-2026-000105", OPERATOR2)  # 마바테크(C003, 담당자2) 고유 파일로 자동 수정 시연
    a = fixer.auto_fix_run(conn, run2["id"])
    settings_service.set_value(conn, "fix_mode", "confirm", OPERATOR)
    conn.commit()
    print(f"자동 수정 {len(a['applied'])}건(안전 조건 충족 건만), 나머지는 확인 대기")
    at(conn, "2026-11-19 15:00")
    ids = fixable(conn, run2["id"], 3, grades=("high", "medium"))
    if ids:
        fixer.apply_fixes(conn, run2["id"], ids, "bulk", OPERATOR2)
        conn.commit()
        print(f"일괄 수정 {len(ids)}건")

    for when in ("2026-11-21 09:00", "2026-11-25 09:00", "2026-11-26 09:00"):
        at(conn, when)
        collect(conn)
    at(conn, "2026-11-26 13:30")
    run5 = upload(conn, "연말정산_C005_2026.xlsx", "SR-2026-000110")          # 자차식품(가상)
    workspace.state(conn, _doc(conn, "SR-2026-000110"), OPERATOR)             # 작업 화면 열기(오류 추적 시작)
    conn.commit()
    at(conn, "2026-11-26 14:05")
    ids = fixable(conn, run5["id"], 2, grades=("high",))
    if ids:
        fixer.apply_fixes(conn, run5["id"], ids, "confirm", OPERATOR)
        conn.commit()
        print(f"자차식품 확인 후 수정 {len(ids)}건")
    at(conn, "2026-11-28 14:00")
    run4 = upload(conn, "연말정산_C004_2026.xlsx", "SR-2026-000107", OPERATOR2)   # 사아유통(가상): 부모 소득요건 기준 변경 전
    d4 = _doc(conn, "SR-2026-000107")
    workspace.state(conn, d4, OPERATOR2)
    conn.commit()
    at(conn, "2026-11-28 14:30")
    ids = fixable(conn, run4["id"], 6)
    if ids:
        fixer.apply_fixes(conn, run4["id"], ids, "confirm", OPERATOR2)
        conn.commit()
        print(f"사아유통 확인 후 수정 {len(ids)}건")
    # 남은 판단 건은 관리자 검토 → 예외 승인(고객사 확인, 가상) → 12/1 마감. 12/6 소득요건 기준 변경으로 결과가 달라져 '정정 검토' 대상이 된다
    at(conn, "2026-12-01 16:00")
    st4 = workspace.state(conn, d4, OPERATOR2)
    left = [f["issue"]["id"] for f in st4["findings"] if f.get("issue") and f["issue"]["status"] in ("open", "in_review")]
    for iid in left:
        issues.transition(conn, d4["id"], iid, "admin_review", OPERATOR2, "고객사 확인 자료로 현행 유지 요청(가상)")
    at(conn, "2026-12-01 17:00")
    for iid in left:
        issues.transition(conn, d4["id"], iid, "accepted", ADMIN, "고객사 확인 자료 확인, 예외 승인(가상)", is_admin=True)
    conn.commit()
    impact.close_document(conn, _doc(conn, "SR-2026-000107"), OPERATOR2)
    conn.commit()
    print(f"사아유통 판단 {len(left)}건 예외 승인 후 마감")

    for when in ("2026-12-03 09:00", "2026-12-06 09:00"):
        at(conn, when)
        collect(conn)

    # ── 12월: 개정 확정 → 변경안 → 회귀 테스트 → 반영 ──────
    item = rows(conn, "SELECT * FROM amendment_items WHERE item_key LIKE '%2212345%'")[0]
    at(conn, "2026-12-06 10:15")
    tracker.confirm_tax_year(conn, item["id"], 2026, ADMIN)
    conn.commit()
    print("SAMPLE-2212345 적용 귀속연도 2026 확인 → 확정, 변경안 자동 생성")
    pid = rows(conn, "SELECT id FROM rule_change_proposals WHERE item_id=?", (item["id"],))[0]["id"]
    at(conn, "2026-12-06 10:40")
    keys = approve_with_retry(conn, pid, ADMIN)
    if keys:
        at(conn, "2026-12-06 11:05")
        p = proposals.get(conn, pid)
        proposals.update(conn, pid, [], keys, ADMIN)
        result = proposals.approve(conn, pid, ADMIN)
        conn.commit()
        rs = result.get("reinspect") or {}
        print(f"의도된 변경 {len(keys)}건 표시 후 재승인 → {result['status']} · 재검수 {rs.get('documents', 0)}건, "
              f"결과 변경 {rs.get('changed_documents', 0)}건")

    # ── 샘플값 일부 검증 처리 ─────────────────────────────
    at(conn, "2026-12-07 09:20")
    v = versions.active_version(conn, 2026)
    targets = [(p["rule_id"], p["param_key"]) for p in versions.param_rows(conn, v["id"])
               if p["is_sample"] and p["rule_id"] in ("YE-10", "YE-11")]
    if targets:
        vpid = proposals.create_verification(conn, 2026, targets, ADMIN, note="공식 출처 확인(가상)")
        conn.commit()
        approve_with_retry(conn, vpid, ADMIN)

    # ── v2.2: 처리 주체별 요청·회신, 관리자 검토, 마감 ─────────
    requests_and_replies(conn)
    more_samples(conn)

    # 정리: 시계를 실제 시각으로 되돌림
    set_clock(None)
    settings_service.set_value(conn, "sample_clock", "", "system")
    for d in rows(conn, "SELECT * FROM documents"):   # v2.1: 작업 화면 요약(남은 항목 수) 채우기
        workspace.state(conn, d)
    # 지난 세법 단계 소식은 모두 이미 확인한 것으로 둔다 → 다음 자동 확인에서 감지된 것만 '새 소식'·우측 하단 알림으로 뜬다
    stage_ids = [r["id"] for r in rows(conn, "SELECT id FROM notifications WHERE kind='stage_change'")]
    for u in rows(conn, "SELECT id FROM users"):
        for nid in stage_ids:
            conn.execute("INSERT OR IGNORE INTO notification_reads(notification_id, user_id, read_at) VALUES (?,?,?)",
                         (nid, u["id"], "2026-12-08 18:00:00"))
    conn.commit()
    at_end = datetime.now().strftime("%Y-%m-%d")
    n = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
         for t in ("amendment_items", "notifications", "documents", "inspection_runs", "change_log", "rule_set_versions", "esrm_outbox")}
    print("\n완료:", ", ".join(f"{k} {v}" for k, v in n.items()), "· 기준일", at_end)
    conn.close()


if __name__ == "__main__":
    main()
