"""시연용 과거 이력 만들기(전부 가상 데이터).

DB를 새로 만들고, 2025년 말부터 오늘까지 실제로 사용한 것처럼 날짜를 앞당겨 가며 기록을 쌓는다.
  - 개정 수집(여러 시점) → 단계 전환·알림 이력
  - 문서 업로드·검수, 확인 후 수정, 건너뛰기, 되돌리기, 자동 수정
  - 개정 확정 → 변경안 → 회귀 테스트 차단 → 의도된 변경 표시 → 반영 → 영향 문서 재검수
  - 샘플값 일부 검증 처리
  - 위 과정의 ESRM 이력

사용:  python scripts/seed_demo.py      (기존 DB·업로드 파일을 지우고 다시 만듦)
"""
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app import db as dbm  # noqa: E402
from app.db import connect, loads, rows, set_clock  # noqa: E402
from app.services import documents, settings_service, tracker, workspace  # noqa: E402
from app.services.fixing import fixer  # noqa: E402
from app.services.inspection import engine  # noqa: E402
from app.services.ruleset import proposals, versions  # noqa: E402
from config.settings import DB_PATH, SAMPLE_XLSX_DIR  # noqa: E402

OPERATOR, ADMIN = "담당자", "관리자"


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
    run2 = upload(conn, "연말정산_C001_2026.xlsx", "SR-2026-000105")  # 같은 양식의 다른 고객사 파일로 자동 수정 시연
    a = fixer.auto_fix_run(conn, run2["id"])
    settings_service.set_value(conn, "fix_mode", "confirm", OPERATOR)
    conn.commit()
    print(f"자동 수정 {len(a['applied'])}건(안전 조건 충족 건만), 나머지는 확인 대기")
    at(conn, "2026-11-19 15:00")
    ids = fixable(conn, run2["id"], 3, grades=("high", "medium"))
    if ids:
        fixer.apply_fixes(conn, run2["id"], ids, "bulk", OPERATOR)
        conn.commit()
        print(f"일괄 수정 {len(ids)}건")

    for when in ("2026-11-21 09:00", "2026-11-25 09:00", "2026-11-26 09:00"):
        at(conn, when)
        collect(conn)
    at(conn, "2026-11-26 13:30")
    run3 = upload(conn, "연말정산_C001_2026_추가.xlsx", "SR-2026-000102")
    at(conn, "2026-11-26 14:05")
    ids = fixable(conn, run3["id"], 2, grades=("high",))
    if ids:
        fixer.apply_fixes(conn, run3["id"], ids, "confirm", OPERATOR)
        conn.commit()
        print(f"확인 후 수정 {len(ids)}건")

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

    # 정리: 시계를 실제 시각으로 되돌림
    set_clock(None)
    settings_service.set_value(conn, "sample_clock", "", "system")
    for d in rows(conn, "SELECT * FROM documents"):   # v2.1: 작업 화면 요약(남은 항목 수) 채우기
        workspace.state(conn, d)
    conn.commit()
    at_end = datetime.now().strftime("%Y-%m-%d")
    n = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
         for t in ("amendment_items", "notifications", "documents", "inspection_runs", "change_log", "rule_set_versions", "esrm_outbox")}
    print("\n완료:", ", ".join(f"{k} {v}" for k, v in n.items()), "· 기준일", at_end)
    conn.close()


if __name__ == "__main__":
    main()
