"""오류 추적(v2.2): 작업 화면이 계산한 오류를 '이슈'로 저장해 처리 주체·상태·해결 여부를 이어서 관리한다.

- 이슈 열쇠 = 룰|시트|칸|종류. 현재 값은 넣지 않는다 → 값을 고쳐도 같은 이슈로 이어진다.
- 해결(resolved)은 재검수 결과로만 정한다: 검사에서 오류가 사라졌을 때. 버튼·요청·회신만으로는 해결되지 않는다.
- 해결된 오류가 다시 나타나면 재오픈(open)하고 재발 횟수를 올린다. 같은 오류는 한 번만 센다.
- 판정·수치는 룰 엔진 결과를 그대로 쓴다. 여기서는 상태만 관리한다.
"""
from app.db import dumps, now_str, one, rows
from app.services import audit, settings_service
from config.settings import load_config

# 상태: 라벨
STATUS = {
    "open": "미처리",
    "in_review": "수정 검토 중",
    "waiting": "회신 대기",
    "replied": "회신 접수",
    "admin_review": "관리자 검토 중",
    "deferred": "보류(건너뜀)",
    "resolved": "해결 완료",
    "accepted": "예외 승인",
}
ACTIVE = {"open", "in_review", "waiting", "replied", "admin_review"}   # 아직 처리할 일이 남은 상태
VERDICT = {"confirmed": "확정 오류", "suspected": "의심 오류", "undeterminable": "확인 불가", "not_checked": "검수 불가"}

# 사람이 바꿀 수 있는 상태 전환(재검수가 정하는 resolved·재오픈은 sync가 한다)
MANUAL_TRANSITIONS = {
    ("open", "in_review"), ("in_review", "open"),
    ("open", "deferred"), ("in_review", "deferred"), ("waiting", "deferred"), ("replied", "deferred"),
    ("admin_review", "deferred"), ("deferred", "open"),
}


class IssueError(Exception):
    pass


def cfg():
    return load_config("rule_owners")


def owner_labels():
    return cfg()["owners"]


def default_owner(conn, rule_id, _settings=None):
    c = cfg()
    over = (_settings if _settings is not None else settings_service.get(conn, "rule_owners")) or {}
    o = over.get(rule_id) or c["rules"].get(rule_id, {}).get("owner") or c["default_owner"]
    return o if o in c["owners"] else c["default_owner"]


def issue_key(f):
    return "|".join([f["rule_id"], f["sheet_key"], f["cell"], str(f["vars"].get("kind", ""))])


def verdict_of(f):
    """판정 수준(새 판정 없이 엔진 결과에서 정함): 샘플값 기준·공제 요건·낮은 신뢰도는 '의심', 근거가 충분하면 '확정'."""
    fixed = cfg()["rules"].get(f["rule_id"], {}).get("verdict")
    if fixed:
        return fixed
    if f["suggested"] is not None and not f["is_sample"] and not f["is_eligibility"] and f["grade"] == "high":
        return "confirmed"
    return "suspected"


def _event(conn, issue_id, actor, kind, frm=None, to=None, detail=None):
    conn.execute("INSERT INTO issue_events(issue_id, ts, actor, kind, from_status, to_status, detail) VALUES (?,?,?,?,?,?,?)",
                 (issue_id, now_str(), actor, kind, frm, to, dumps(detail) if detail is not None else None))


def sync(conn, document, items, findings, version_id, actor=None):
    """검사 결과(items·findings는 같은 순서)와 저장된 이슈를 맞추고, 각 item에 issue 정보를 붙인다.

    - 새 오류 → open(건너뛴 오류면 deferred)
    - 해결됐던 오류가 다시 나옴 → open(재오픈)
    - 진행 중·보류 이슈가 검사에서 사라짐 → resolved(재검수로 해결 확인)
    """
    who = actor or "system(재검수)"
    ts = now_str()
    overrides = settings_service.get(conn, "rule_owners") or {}
    existing = {r["issue_key"]: dict(r) for r in rows(conn, "SELECT * FROM issues WHERE document_id=?", (document["id"],))}
    seen = {}
    for item, f in zip(items, findings):
        k = issue_key(f)
        if k in seen:                       # 같은 칸·같은 룰·같은 종류가 두 번 나오면 한 이슈로 센다
            item["issue"] = seen[k]
            continue
        verdict = verdict_of(f)
        ex = existing.get(k)
        if ex is None:
            status = "deferred" if item["skipped"] else "open"
            owner = default_owner(conn, f["rule_id"], overrides)
            # 같은 문서를 두 요청이 동시에 열어도 이슈가 겹치지 않게(OR IGNORE = Postgres ON CONFLICT DO NOTHING)
            cur = conn.execute(
                "INSERT OR IGNORE INTO issues(document_id, issue_key, rule_id, stage, sheet_key, cell, emp_masked, verdict, owner, "
                "status, first_seen_at, last_seen_at, last_version_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (document["id"], k, f["rule_id"], item["stage"], f["sheet_key"], f["cell"], f["row_key_masked"], verdict,
                 owner, status, ts, ts, version_id))
            ex = dict(one(conn, "SELECT * FROM issues WHERE document_id=? AND issue_key=?", (document["id"], k)))
            if cur.rowcount == 1:
                _event(conn, ex["id"], who, "detected", None, status, {"version_id": version_id})
        else:
            status, reopen = ex["status"], ex["reopen_count"]
            new_status = status
            if status == "resolved":
                new_status, reopen = "open", reopen + 1
            elif status == "deferred" and not item["skipped"]:
                new_status = "open"                     # 값이 바뀌어 건너뛰기가 풀림
            elif status in ACTIVE and item["skipped"]:
                new_status = "deferred"
            owner = ex["owner"] if ex["owner_overridden"] else default_owner(conn, f["rule_id"], overrides)
            resolved_at = None if status == "resolved" else ex["resolved_at"]
            conn.execute("UPDATE issues SET last_seen_at=?, last_version_id=?, verdict=?, owner=?, status=?, reopen_count=?, "
                         "stage=?, emp_masked=?, resolved_at=? WHERE id=?",
                         (ts, version_id, verdict, owner, new_status, reopen, item["stage"], f["row_key_masked"], resolved_at,
                          ex["id"]))
            if new_status != status:
                kind = "reopened" if status == "resolved" else "status"
                _event(conn, ex["id"], who, kind, status, new_status, {"version_id": version_id})
                if kind == "reopened":
                    audit.log(conn, who, "ISSUE_REOPEN", "issue", ex["id"], {"rule_id": f["rule_id"], "cell": f["cell"]})
            ex = dict(ex, status=new_status, owner=owner, reopen_count=reopen)
        info = {"id": ex["id"], "status": ex["status"], "status_label": STATUS[ex["status"]], "owner": ex["owner"],
                "owner_label": owner_labels().get(ex["owner"], ex["owner"]), "owner_overridden": bool(ex["owner_overridden"]),
                "verdict": verdict, "verdict_label": VERDICT[verdict], "reopen_count": ex["reopen_count"],
                "first_seen_at": ex["first_seen_at"], "due_date": ex["due_date"]}
        seen[k] = info
        item["issue"] = info
    for k, ex in existing.items():
        if k in seen or ex["status"] not in ACTIVE | {"deferred"}:
            continue
        conn.execute("UPDATE issues SET status='resolved', resolved_at=?, resolved_by=?, last_version_id=? WHERE id=?",
                     (ts, who, version_id, ex["id"]))
        _event(conn, ex["id"], who, "resolved", ex["status"], "resolved", {"version_id": version_id, "by": "recheck"})


def summary(conn, document_id):
    """문서의 이슈 현황: 상태별·처리 주체별 건수, 최근 해결 목록."""
    by_status = {k: 0 for k in STATUS}
    by_owner = {k: 0 for k in owner_labels()}
    for r in rows(conn, "SELECT status, owner, COUNT(*) AS n FROM issues WHERE document_id=? GROUP BY status, owner", (document_id,)):
        by_status[r["status"]] = by_status.get(r["status"], 0) + r["n"]
        if r["status"] in ACTIVE:
            by_owner[r["owner"]] = by_owner.get(r["owner"], 0) + r["n"]
    total = sum(by_status.values())
    resolved = [dict(r) for r in rows(
        conn, "SELECT id, rule_id, sheet_key, cell, emp_masked, resolved_at, resolved_by, reopen_count FROM issues "
              "WHERE document_id=? AND status='resolved' ORDER BY resolved_at DESC, id DESC LIMIT 20", (document_id,))]
    return {"total": total, "by_status": by_status, "by_owner": by_owner,
            "active": sum(by_status[s] for s in ACTIVE), "resolved_list": resolved}


def get(conn, document_id, issue_id):
    r = one(conn, "SELECT * FROM issues WHERE id=? AND document_id=?", (issue_id, document_id))
    if r is None:
        raise IssueError("이슈를 찾을 수 없습니다")
    return r


def set_owner(conn, document_id, issue_id, owner, actor):
    if owner not in owner_labels():
        raise IssueError("알 수 없는 처리 주체입니다")
    r = get(conn, document_id, issue_id)
    if r["owner"] == owner:
        return
    conn.execute("UPDATE issues SET owner=?, owner_overridden=1 WHERE id=?", (owner, issue_id))
    _event(conn, issue_id, actor, "owner", None, None, {"before": r["owner"], "after": owner})
    audit.log(conn, actor, "ISSUE_OWNER_CHANGE", "issue", issue_id, {"before": r["owner"], "after": owner})


def transition(conn, document_id, issue_id, to, actor, note=None):
    """사람이 바꾸는 상태 전환. resolved·재오픈은 여기서 할 수 없다(재검수가 정함)."""
    r = get(conn, document_id, issue_id)
    if (r["status"], to) not in MANUAL_TRANSITIONS:
        raise IssueError(f"'{STATUS.get(r['status'], r['status'])}'에서 '{STATUS.get(to, to)}'(으)로 바꿀 수 없습니다")
    conn.execute("UPDATE issues SET status=? WHERE id=?", (to, issue_id))
    _event(conn, issue_id, actor, "status", r["status"], to, {"note": note} if note else None)
    audit.log(conn, actor, "ISSUE_STATUS", "issue", issue_id, {"from": r["status"], "to": to})


def timeline(conn, document_id, issue_id):
    get(conn, document_id, issue_id)
    return [dict(r) for r in rows(conn, "SELECT ts, actor, kind, from_status, to_status, detail FROM issue_events "
                                        "WHERE issue_id=? ORDER BY id", (issue_id,))]
