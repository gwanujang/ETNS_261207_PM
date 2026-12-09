"""'이어서 검수' 목록: 문서별 오류 검수 진행률과 이어서 할 작업. 첫 화면과 '할 일' 패널이 같은 계산·링크를 쓴다.

계산은 DB에 남은 검수 기록만 쓴다(문서를 다시 검사하지 않음). 작업 화면에서 고치면 issues가 바로 갱신되므로
첫 화면으로 돌아오면 최신 상태가 보인다.

- 진행률 = 처리한 오류 ÷ 발견된 전체 오류 × 100
  · 처리 완료 = 재검수로 해결 확인(resolved) 또는 예외 승인(accepted) — 제품이 이미 '처리 완료'로 보는 상태
  · 정정 검토(CORRECTION) 이슈는 기준 변경 재검토로 따로 센다
- 변경 기준 재검토 = 지금 남아 있는 오류 중, 가장 최근 기준 변경 재검수에서 새로 생기거나 제안 값이 바뀐 오류
                    + 마감 문서의 미처리 정정 검토 대상
- 검수 전 = 검수 기록이 없거나, 빈 양식이라 검사한 직원이 0명
- 오류 추적 기록(issues)이 없는 옛 문서: 마지막 검수 결과로 '미처리 N건'만 보여 준다(전체·처리 건수를 재구성할 수 없음)
"""
from app.db import loads, one, rows
from app.services import access, issues

DONE = {"resolved", "accepted"}


def _last_worked(conn, d):
    ts = [d["uploaded_at"]]
    for sql in ("SELECT MAX(created_at) m FROM change_log WHERE document_id=?",
                "SELECT MAX(e.ts) m FROM issue_events e JOIN issues i ON i.id=e.issue_id WHERE i.document_id=?"):
        r = one(conn, sql, (d["id"],))
        if r and r["m"]:
            ts.append(r["m"])
    return max(ts)


def _review_ids(conn, doc_id, active):
    """변경 기준 재검토 대상 이슈 id."""
    out = {r["id"] for r in active if r["rule_id"] == issues.CORRECTION_RULE}
    rr = one(conn, "SELECT diff FROM reinspect_results WHERE document_id=? ORDER BY id DESC LIMIT 1", (doc_id,))
    if rr:
        diff = loads(rr["diff"], {})
        keys = {(x["rule_id"], x["cell"]) for x in (diff.get("added") or []) + (diff.get("changed") or [])}
        out |= {r["id"] for r in active if (r["rule_id"], r["cell"]) in keys}
    return out


def review_issue_ids(conn, doc_id):
    active = rows(conn, "SELECT id, rule_id, cell, status FROM issues WHERE document_id=?", (doc_id,))
    return sorted(_review_ids(conn, doc_id, [r for r in active if r["status"] in issues.UNFINISHED]))


def summarize(conn, d):
    """한 문서의 진행 요약 + 행을 눌렀을 때 열 화면(link)."""
    base = f"/work/{d['id']}"
    run = one(conn, "SELECT id, finding_count, employee_count FROM inspection_runs WHERE document_id=? ORDER BY id DESC LIMIT 1", (d["id"],))
    all_issues = rows(conn, "SELECT id, rule_id, cell, status FROM issues WHERE document_id=?", (d["id"],))
    active = [r for r in all_issues if r["status"] in issues.UNFINISHED]
    review = len(_review_ids(conn, d["id"], active))
    main = [r for r in all_issues if r["rule_id"] != issues.CORRECTION_RULE]
    s = {"document_id": d["id"], "review": review, "last_worked": _last_worked(conn, d), "closed": bool(d.get("closed_at"))}

    if not all_issues and (run is None or not run["employee_count"]):     # 검사한 적 없음 / 빈 양식(입력 전)
        s.update(kind="before", label="검수 전", pct=None, todo=0, action="검수 시작", link=base)
    elif not main and not all_issues:
        # 오류 추적 기록이 없는 옛 문서: 마지막 검수 결과만 있다
        ws = one(conn, "SELECT open_count FROM work_summary WHERE document_id=?", (d["id"],))
        left = ws["open_count"] if ws else (run["finding_count"] or 0)
        if left:
            s.update(kind="legacy", label=f"미처리 {left}건", pct=None, todo=left, action=f"미처리 {left}건", link=base + "?filter=todo")
        else:
            s.update(kind="clean", label="발견된 오류 없음", pct=None, todo=0, action="열기", link=base)
    elif not main:
        s.update(kind="clean", label="발견된 오류 없음", pct=None, todo=0, action="열기", link=base)
    else:
        done = sum(1 for r in main if r["status"] in DONE)
        todo = sum(1 for r in main if r["status"] in issues.UNFINISHED)
        pct = round(100 * done / len(main))
        s.update(kind="progress", pct=pct, done=done, total=len(main), todo=todo,
                 label="기존 검수 완료" if todo == 0 else f"{pct}% · {done} / {len(main)}건 처리")
        if todo:
            s.update(action=f"미처리 {todo}건", link=base + "?filter=todo")
        else:
            s.update(action="열기", link=base)
    if review:      # 미처리와 함께 있어도 기준 변경 재검토부터 연다
        s.update(action=f"변경 기준 재검토 {review}건", link=base + "?filter=review")
        if s["kind"] == "progress" and s["todo"] == 0:
            s["label"] = "기존 검수 완료"
    return s


def recent(conn, user, limit=5, pending_only=False):
    """최근 작업한 문서(마지막 작업 시각 순). pending_only면 이어서 할 일이 있는 문서만."""
    scope, sargs = access.scope_sql(conn, user)
    docs = rows(conn, "SELECT d.*, r.client_name FROM documents d "
                      "LEFT JOIN esrm_mock_requests r ON r.request_no=d.esrm_request_no WHERE d.deleted_at IS NULL" + scope, sargs)
    out = []
    for d in docs:
        d = dict(d)
        d["p"] = summarize(conn, d)
        if pending_only and not (d["p"]["todo"] or d["p"]["review"] or d["p"]["kind"] == "before"):
            continue
        out.append(d)
    out.sort(key=lambda d: (d["p"]["last_worked"] or "", d["id"]), reverse=True)
    return out[:limit]
