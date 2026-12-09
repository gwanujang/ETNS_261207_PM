"""확인·보완 요청(v2.2 P2): 오류(이슈)를 임직원·고객사에 확인 요청하고 회신을 받아 재검수로 해결을 확인한다.

- 실제 발송은 하지 않는다. 담당자가 직접 전달했다는 기록(manual) 또는 ESRM 모의 기록(esrm_mock)만 남긴다.
- 같은 직원(임직원 요청) 또는 같은 문서(고객사 요청)의 열린 이슈를 한 요청으로 묶는다.
- 이미 요청 중인 이슈는 다시 요청할 수 없다(중복 요청 방지).
- 회신 등록은 해결이 아니다: 이슈는 '회신 접수'가 되고, 자료를 반영한 뒤 재검수에서 오류가 사라져야 해결된다.
- 요청문에는 주민번호·연락처·이메일·사번 원문을 넣지 않는다(검사 후 거부).
"""
from datetime import timedelta

from app.db import dumps, now_str, one, rows
from app.services import audit, esrm_service, issues, privacy, settings_service
from config.settings import load_config

TARGET = {"employee": "임직원", "client": "고객사 담당자"}
CHANNEL = {"manual": "직접 전달 기록", "esrm_mock": "ESRM 모의 전달"}
REQ_STATUS = {"sent": "회신 대기", "replied": "회신 접수", "closed": "종료(해결)", "cancelled": "취소"}
OPEN_REQ = ("sent", "replied")
REQUESTABLE = {"open", "in_review", "replied"}      # 요청을 새로 걸 수 있는 이슈 상태


class FollowupError(Exception):
    pass


def evidence_for(rule_id):
    c = load_config("evidence_items")
    return c["rules"].get(rule_id) or c["default"]


def open_map(conn, document_id):
    """이슈 id → 열린 요청 정보."""
    out = {}
    for r in rows(conn, "SELECT r.id, r.request_no, r.status, r.target, r.due_date, r.channel, ri.issue_id FROM requests r "
                        "JOIN request_issues ri ON ri.request_id=r.id WHERE r.document_id=? AND r.status IN ('sent','replied')",
                  (document_id,)):
        out[r["issue_id"]] = {"id": r["id"], "no": r["request_no"], "status": r["status"], "status_label": REQ_STATUS[r["status"]],
                              "target": r["target"], "target_label": TARGET[r["target"]], "due_date": r["due_date"],
                              "channel_label": CHANNEL[r["channel"]]}
    return out


def _bundle(conn, document, issue, target):
    """요청에 함께 넣을 이슈: 같은 처리 주체 + (임직원이면 같은 직원) + 요청 가능한 상태 + 열린 요청 없음."""
    busy = set(open_map(conn, document["id"]))
    cands = rows(conn, "SELECT * FROM issues WHERE document_id=? AND owner=? ORDER BY stage, sheet_key, id",
                 (document["id"], target))
    out = []
    for r in cands:
        if r["id"] in busy or r["status"] not in REQUESTABLE:
            continue
        if target == "employee" and (r["emp_hash"] or r["id"]) != (issue["emp_hash"] or issue["id"]):
            continue
        out.append(dict(r))
    return out


def _labels(conn, document, issue_rows):
    """이슈 → 화면에 보일 제목·위치·설명(작업 화면과 같은 문구, 개인정보 마스킹)."""
    from app.services import workspace
    st_items = {}
    doc, _p, _v = workspace.load_current(conn, document)
    version, _run = workspace.pinned_version(conn, document)
    findings, meta = workspace.evaluate_doc(conn, document, doc, version["id"])
    items = workspace._decorate(conn, document, findings, meta, version["id"], doc.letters)
    for item, f in zip(items, findings):
        st_items.setdefault(issues.issue_key(f), item)
    out = []
    for r in issue_rows:
        it = st_items.get(r["issue_key"])
        out.append({"id": r["id"], "rule_id": r["rule_id"],
                    "title": it["title"] if it else r["rule_id"],
                    "location": it["location"] if it else f"{r['sheet_key']} {r['cell']}",
                    "description": it["description"] if it else "",
                    "evidence": evidence_for(r["rule_id"])})
    return out


def _body(document, target, labels, due, emp_masked):
    head = (f"[연말정산 {'보완' if target == 'employee' else '확인'} 요청] {document['tax_year']} 귀속 · "
            f"ESRM {document['esrm_request_no']}\n\n")
    if target == "employee":
        greet = (f"안녕하세요. 연말정산 검토 중 아래 항목의 확인·보완이 필요합니다."
                 f"{' (대상: 사번 ' + emp_masked + ')' if emp_masked else ''}\n\n")
    else:
        greet = "안녕하세요. 연말정산 검토 중 급여·인사 원천자료 기준으로 확인이 필요한 항목이 있습니다.\n\n"
    lines = []
    for n, x in enumerate(labels, 1):
        lines.append(f"{n}. {x['title']} ({x['location']})\n   - 내용: {x['description']}")
        if target == "employee":
            lines.append("   - 필요 자료: " + ", ".join(x["evidence"]))
    tail = (f"\n\n회신 기한: {due}\n"
            "보내 주신 자료는 담당자가 확인한 뒤 반영합니다. 회신 전까지 해당 항목은 임의로 수정하지 않고 보류합니다.\n"
            "증빙 원본은 일반 메일에 첨부하지 말고 회사가 정한 보안 경로로 보내 주세요.")
    return privacy.strip_pii(privacy.mask_text(head + greet + "\n".join(lines) + tail))


def draft(conn, document, issue_id):
    """[요청문 만들기]: 묶을 이슈 + 요청문 초안 + 기본 기한(업무 기준일 +7일)."""
    issue = issues.get(conn, document["id"], issue_id)
    target = issue["owner"]
    if target not in TARGET:
        raise FollowupError("이 오류는 임직원·고객사 요청 대상이 아닙니다. 처리 주체를 먼저 바꾸세요.")
    busy = open_map(conn, document["id"])
    if issue_id in busy:
        raise FollowupError(f"이미 요청 중입니다({busy[issue_id]['no']})")
    if issue["status"] not in REQUESTABLE:
        raise FollowupError(f"'{issues.STATUS[issue['status']]}' 상태에서는 요청할 수 없습니다")
    bundle = _bundle(conn, document, issue, target)
    due = (settings_service.today(conn) + timedelta(days=7)).isoformat()
    labels = _labels(conn, document, bundle)
    recipient = f"사번 {issue['emp_masked']}" if target == "employee" and issue["emp_masked"] else TARGET[target]
    return {"target": target, "target_label": TARGET[target], "recipient_label": recipient, "due_date": due,
            "issues": labels, "body": _body(document, target, labels, due, issue["emp_masked"] if target == "employee" else None),
            "channels": CHANNEL}


def _esrm(conn, document, event, req_no, issue_rows, method, actor, target=None):
    types = {}
    for r in issue_rows:
        types[r["rule_id"]] = types.get(r["rule_id"], 0) + 1
    esrm_service.record(conn, document["esrm_request_no"], event,
                        {"document_ref": document["id"], "tax_year": document["tax_year"], "request_ref": req_no,
                         "target": target, "error_types": types, "counts": {"issues": len(issue_rows)},
                         "method": method, "approver": (actor or "")[:40]},
                        client_code=document["client_code"])


def create(conn, document, issue_ids, body, due_date, channel, actor):
    """요청 전달 기록: 요청 1건 + 이슈 연결 + 이슈 상태 '회신 대기'."""
    if channel not in CHANNEL:
        raise FollowupError("전달 방법을 고르세요")
    body = (body or "").strip()
    if not body:
        raise FollowupError("요청 내용이 비었습니다")
    if len(body) > 4000:
        raise FollowupError("요청 내용이 너무 깁니다(4,000자 이내)")
    hits = privacy.find_pii(body)
    if hits:
        raise FollowupError(f"요청문에 개인정보({', '.join(hits)})가 들어 있습니다. 지우고 다시 시도하세요.")
    ids = sorted({int(i) for i in (issue_ids or [])})
    if not ids:
        raise FollowupError("요청할 항목이 없습니다")
    busy = open_map(conn, document["id"])
    picked = []
    for iid in ids:
        r = issues.get(conn, document["id"], iid)
        if iid in busy:
            raise FollowupError(f"이미 요청 중인 항목이 있습니다({busy[iid]['no']})")
        if r["status"] not in REQUESTABLE:
            raise FollowupError(f"'{issues.STATUS[r['status']]}' 상태 항목은 요청할 수 없습니다")
        picked.append(dict(r))
    targets = {r["owner"] for r in picked}
    if len(targets) != 1 or not targets <= set(TARGET):
        raise FollowupError("처리 주체가 같은 임직원·고객사 항목만 한 요청으로 묶을 수 있습니다")
    target = targets.pop()
    if target == "employee" and len({r["emp_hash"] or r["id"] for r in picked}) != 1:
        raise FollowupError("임직원 요청은 한 직원의 항목만 묶을 수 있습니다")
    ts = now_str()
    recipient = (f"사번 {picked[0]['emp_masked']}" if target == "employee" and picked[0]["emp_masked"] else TARGET[target])
    cur = conn.execute("INSERT INTO requests(document_id, target, recipient_label, channel, body, due_date, status, created_by, "
                       "created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                       (document["id"], target, recipient, channel, body, (due_date or "")[:10] or None, "sent", actor, ts))
    rid = cur.lastrowid
    req_no = f"RQ-{document['tax_year']}-{rid:06d}"
    conn.execute("UPDATE requests SET request_no=? WHERE id=?", (req_no, rid))
    for r in picked:
        conn.execute("INSERT INTO request_issues(request_id, issue_id) VALUES (?,?)", (rid, r["id"]))
        conn.execute("UPDATE issues SET status='waiting', due_date=? WHERE id=?", ((due_date or "")[:10] or None, r["id"]))
        issues._event(conn, r["id"], actor, "request", r["status"], "waiting",
                      {"request_no": req_no, "target": target, "channel": channel})
    audit.log(conn, actor, "REQUEST_SENT", "request", req_no,
              {"document_id": document["id"], "target": target, "channel": channel, "issues": len(picked)})
    _esrm(conn, document, "REQUEST_SENT", req_no, picked, "request", actor, target)
    return {"request_no": req_no, "id": rid}


def _get(conn, document, rid):
    r = one(conn, "SELECT * FROM requests WHERE id=? AND document_id=?", (rid, document["id"]))
    if r is None:
        raise FollowupError("요청을 찾을 수 없습니다")
    return r


def _linked(conn, rid):
    return [dict(x) for x in rows(conn, "SELECT i.* FROM issues i JOIN request_issues ri ON ri.issue_id=i.id "
                                        "WHERE ri.request_id=? ORDER BY i.id", (rid,))]


def reply(conn, document, rid, text, actor):
    """회신 등록: 요청 '회신 접수', 연결된 대기 이슈도 '회신 접수'. 해결 여부는 이어지는 재검수가 정한다."""
    req = _get(conn, document, rid)
    if req["status"] != "sent":
        raise FollowupError(f"'{REQ_STATUS[req['status']]}' 요청에는 회신을 등록할 수 없습니다")
    text = (text or "").strip()
    if not text:
        raise FollowupError("회신 내용을 적어 주세요(예: 증빙 확인 결과, 고객사 답변 요지)")
    hits = privacy.find_pii(text)
    if hits:
        raise FollowupError(f"회신 내용에 개인정보({', '.join(hits)})가 들어 있습니다. 요지만 적어 주세요.")
    ts = now_str()
    conn.execute("UPDATE requests SET status='replied', reply_text=?, replied_at=?, replied_by=? WHERE id=?",
                 (text[:2000], ts, actor, rid))
    linked = _linked(conn, rid)
    for r in linked:
        if r["status"] == "waiting":
            conn.execute("UPDATE issues SET status='replied' WHERE id=?", (r["id"],))
            issues._event(conn, r["id"], actor, "reply", "waiting", "replied", {"request_no": req["request_no"]})
    audit.log(conn, actor, "REQUEST_REPLIED", "request", req["request_no"], {"document_id": document["id"]})
    _esrm(conn, document, "REQUEST_REPLIED", req["request_no"], linked, "reply", actor, req["target"])
    return {"request_no": req["request_no"]}


def cancel(conn, document, rid, actor):
    req = _get(conn, document, rid)
    if req["status"] not in OPEN_REQ:
        raise FollowupError("이미 끝난 요청입니다")
    conn.execute("UPDATE requests SET status='cancelled', closed_at=? WHERE id=?", (now_str(), rid))
    for r in _linked(conn, rid):
        if r["status"] in ("waiting", "replied"):
            conn.execute("UPDATE issues SET status='open' WHERE id=?", (r["id"],))
            issues._event(conn, r["id"], actor, "request_cancel", r["status"], "open", {"request_no": req["request_no"]})
    audit.log(conn, actor, "REQUEST_CANCEL", "request", req["request_no"], {"document_id": document["id"]})


def close_finished(conn, document_id, actor=None):
    """연결된 이슈가 모두 끝난(해결·예외 승인·보류) 요청은 종료한다."""
    for req in rows(conn, "SELECT id, request_no FROM requests WHERE document_id=? AND status IN ('sent','replied')", (document_id,)):
        linked = _linked(conn, req["id"])
        if linked and all(r["status"] in ("resolved", "accepted", "deferred") for r in linked):
            conn.execute("UPDATE requests SET status='closed', closed_at=? WHERE id=?", (now_str(), req["id"]))
            audit.log(conn, actor or "system(재검수)", "REQUEST_CLOSED", "request", req["request_no"], {"document_id": document_id})


def list_for(conn, document_id):
    out = []
    for r in rows(conn, "SELECT * FROM requests WHERE document_id=? ORDER BY id DESC", (document_id,)):
        d = {k: r[k] for k in ("id", "request_no", "target", "recipient_label", "channel", "due_date", "status", "created_by",
                               "created_at", "replied_at", "reply_text")}
        d.update(target_label=TARGET[r["target"]], channel_label=CHANNEL[r["channel"]], status_label=REQ_STATUS[r["status"]],
                 issue_count=len(_linked(conn, r["id"])))
        out.append(d)
    return out
