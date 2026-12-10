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


def _closed_change(conn, d):
    """마감 문서의 정정 검토 → {title(원인 개정), auto: False, closed: True}."""
    from app.services import impact, workspace
    corr = impact.latest_correction(conn, d["id"])
    run = one(conn, "SELECT rule_set_version_id FROM inspection_runs WHERE document_id=? ORDER BY id DESC LIMIT 1", (d["id"],))
    if not corr or not run or not corr["last_version_id"]:
        return None
    titles = list(dict.fromkeys(t for t in workspace.rule_causes(conn, run["rule_set_version_id"], corr["last_version_id"]).values() if t))
    return {"title": " · ".join(titles[:2]) or "마감 후 기준 변경", "auto": False, "closed": True, "label": corr["cell"]}


def _review_ids(conn, doc_id, active):
    """변경 기준 재검토 대상 이슈 id."""
    corr = [r["id"] for r in active if r["rule_id"] == issues.CORRECTION_RULE]
    out = {max(corr)} if corr else set()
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


# ── 급한 일(우선순위) ─────────────────────────────────────
# 문서마다 가장 급한 이유 하나로 순위를 매긴다. 위에 있을수록 급하다(같은 단계면 숫자가 큰 쪽이 먼저).
URGENCY = [
    ("overdue", "회신 기한 지남", "overdue"),
    ("review", "세법 변경 재검토", "review"),         # 기준이 바뀌면 이미 낸 결과가 틀릴 수 있어 회신 반영보다 먼저
    ("replied", "회신 도착 · 반영 필요", "replied"),
    ("admin", "관리자 검토 요청", "admin"),
    ("todo", "미처리 오류", "todo"),
    ("before", "검수 전", None),
]
LEVEL = {k: i for i, (k, _l, _f) in enumerate(URGENCY)}


def _reasons(conn, d, p, today, is_admin):
    """문서의 급한 이유들 → [{key, label, count, detail}] (급한 순)."""
    out = []
    late = rows(conn, "SELECT due_date FROM requests WHERE document_id=? AND status='sent' AND due_date IS NOT NULL AND due_date<?",
                (d["id"], today))
    if late:
        from datetime import date
        days = max((date.fromisoformat(today) - date.fromisoformat(r["due_date"][:10])).days for r in late)
        out.append({"key": "overdue", "count": len(late), "metric": days, "detail": f"요청 {len(late)}건 · 최대 {days}일 지남"})
    n = lambda st: conn.execute("SELECT COUNT(*) FROM issues WHERE document_id=? AND status=?", (d["id"], st)).fetchone()[0]
    replied = n("replied")
    if replied:
        out.append({"key": "replied", "count": replied, "metric": replied, "detail": f"회신 {replied}건 반영"})
    if p["review"]:
        from app.services.ruleset import versions
        chg = _closed_change(conn, d) if d.get("closed_at") else versions.doc_change(conn, d["id"])
        out.append({"key": "review", "count": p["review"], "metric": p["review"], "change": chg,
                    "detail": (f"{chg['title']} 반영 · " if chg else "") + f"재검토 {p['review']}건"})
    if is_admin:
        adm = n("admin_review")
        if adm:
            out.append({"key": "admin", "count": adm, "metric": adm, "detail": f"검토 {adm}건"})
    if p["todo"]:
        out.append({"key": "todo", "count": p["todo"], "metric": p["todo"], "detail": f"남은 오류 {p['todo']}건"})
    if p["kind"] == "before":
        out.append({"key": "before", "count": 0, "metric": 0, "detail": "아직 검사 전"})
    labels = {k: l for k, l, _f in URGENCY}
    for r in out:
        r["label"] = labels[r["key"]]
    return out


def urgent(conn, user, limit=5):
    """첫 화면 '이어서 검수'·할 일 패널: 급한 일이 있는 문서를 우선순위 순서로. 마감 문서는 정정 검토만 급한 일로 본다.
    → (상위 limit개, 전체 수). 각 항목: 문서 + p(진행 요약) + reasons + top(가장 급한 이유) + link."""
    from app.services import settings_service
    today = settings_service.today(conn).isoformat()
    decide = access.can_decide(conn, user)
    scope, sargs = access.scope_sql(conn, user)
    docs = rows(conn, "SELECT d.*, r.client_name, r.request_type, COALESCE(d.latest_request_no, d.esrm_request_no) AS cur_request_no "
                      "FROM documents d LEFT JOIN esrm_mock_requests r ON r.request_no=COALESCE(d.latest_request_no, d.esrm_request_no) WHERE d.deleted_at IS NULL" + scope, sargs)
    out = []
    for d in docs:
        d = dict(d)
        d["p"] = summarize(conn, d)
        rs = _reasons(conn, d, d["p"], today, decide)
        if d["closed_at"]:
            rs = [r for r in rs if r["key"] == "review"]
        if not rs:
            continue
        d["reasons"], d["top"] = rs, rs[0]
        flt = dict((k, f) for k, _l, f in URGENCY)[rs[0]["key"]]
        d["link"] = f"/work/{d['id']}" + (f"?filter={flt}" if flt else "")
        out.append(d)
    # 급한 이유 단계 → 그 이유의 크기(지난 일수·건수) → 남은 오류가 많은 문서 → 최근 문서
    out.sort(key=lambda d: (LEVEL[d["top"]["key"]], -d["top"]["metric"], -(d["p"].get("todo") or 0), -d["id"]))
    for i, d in enumerate(out, start=1):
        d["rank"] = i
    return out[:limit], len(out)
