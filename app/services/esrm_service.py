"""ESRM 히스토리: 처리 이벤트를 요청 번호 단위로 기록. 개인정보 없이 메타데이터만(화이트리스트 스키마 + 패턴 검사).

흐름: record() → 스키마·PII 검사 → esrm_outbox(pending) → 어댑터 전송 → sent / failed(재시도).
"""
import json
import os

import jsonschema

from app.adapters.esrm import get_adapter
from app.db import dumps, loads, now_str, one, rows
from app.services import audit, privacy, settings_service
from config.settings import load_schema

EVENT_TYPES = {
    "INSPECTION_REQUESTED": "검수 요청",
    "INSPECTION_COMPLETED": "검수 완료",
    "FIX_APPROVED": "수정 승인",
    "AUTO_FIXED": "자동 수정",
    "RULE_APPLIED": "기준 반영",
    "IMPACT_REINSPECTED": "영향 문서 재검수",
    "REQUEST_SENT": "확인·보완 요청 전달",
    "REQUEST_REPLIED": "회신 접수",
    "ISSUE_DECIDED": "관리자 판단",
}
SYSTEM_REQUEST_NO = "SYS-RULE"
MAX_ATTEMPTS = 5


class EsrmRejected(Exception):
    pass


def validate(payload: dict):
    """스키마 위반·개인정보 패턴이면 EsrmRejected."""
    try:
        jsonschema.validate(payload, load_schema("esrm_event"))
    except jsonschema.ValidationError as e:
        raise EsrmRejected(f"허용되지 않은 필드/형식: {e.message}") from None
    hits = privacy.find_pii(json.dumps(payload, ensure_ascii=False))
    if hits:
        raise EsrmRejected(f"개인정보 패턴 검출: {', '.join(hits)}")


def adapter(conn):
    return get_adapter(os.environ.get("ESRM_ADAPTER") or settings_service.get(conn, "esrm_adapter"))


def record(conn, request_no, event_type, payload, client_code=None):
    if event_type not in EVENT_TYPES:
        raise ValueError(event_type)
    payload = {k: v for k, v in payload.items() if v is not None}
    payload.setdefault("occurred_at", now_str())
    try:
        validate(payload)
    except EsrmRejected as e:
        conn.execute("INSERT INTO esrm_outbox(request_no, client_code, event_type, payload, status, last_error, created_at) "
                     "VALUES (?,?,?,?,?,?,?)", (request_no, client_code, event_type, "{}", "rejected", str(e), now_str()))
        audit.log(conn, "system", "ESRM_REJECTED", "esrm", request_no, {"event": event_type, "error": str(e)}, result="error")
        return None
    cur = conn.execute("INSERT INTO esrm_outbox(request_no, client_code, event_type, payload, status, created_at) VALUES (?,?,?,?,?,?)",
                       (request_no, client_code, event_type, dumps(payload), "pending", now_str()))
    oid = cur.lastrowid
    dispatch(conn, oid)
    return oid


def dispatch(conn, outbox_id):
    o = one(conn, "SELECT * FROM esrm_outbox WHERE id=?", (outbox_id,))
    if o is None or o["status"] in ("sent", "rejected"):
        return
    try:
        adapter(conn).record_event(conn, o["request_no"], o["event_type"], loads(o["payload"], {}), outbox_id)
        conn.execute("UPDATE esrm_outbox SET status='sent', attempts=attempts+1, sent_at=?, last_error=NULL WHERE id=?",
                     (now_str(), outbox_id))
    except Exception as e:  # 어댑터 실패는 아웃박스에 남기고 재시도
        conn.execute("UPDATE esrm_outbox SET status='failed', attempts=attempts+1, last_error=? WHERE id=?",
                     (str(e)[:300], outbox_id))


def retry_failed(conn):
    ids = [r["id"] for r in rows(conn, "SELECT id FROM esrm_outbox WHERE status IN ('pending','failed') AND attempts<?", (MAX_ATTEMPTS,))]
    for i in ids:
        dispatch(conn, i)
    return len(ids)


# ── payload 빌더(메타데이터만) ─────────────────────────────────
def _file_hash12(conn, document_id):
    d = one(conn, "SELECT sha256 FROM documents WHERE id=?", (document_id,))
    return d["sha256"][:12] if d else None


def run_payload(conn, run, actor):
    snap = loads(run["rule_snapshot"], {})
    fs = rows(conn, "SELECT rule_id, status FROM findings WHERE run_id=?", (run["id"],))
    types = {}
    for f in fs:
        types[f["rule_id"]] = types.get(f["rule_id"], 0) + 1
    doc = one(conn, "SELECT tax_year FROM documents WHERE id=?", (run["document_id"],))
    return {"run_code": run["run_code"], "document_ref": run["document_id"], "file_hash12": _file_hash12(conn, run["document_id"]),
            "tax_year": doc["tax_year"], "ruleset_version": snap.get("label"), "rule_versions": snap.get("rules"),
            "counts": {"employees": run["employee_count"], "findings": len(fs),
                       "pending": sum(1 for f in fs if f["status"] == "pending")},
            "error_types": types, "approver": actor}


def fix_payload(conn, run, applied_ids, method, actor):
    fs = rows(conn, "SELECT rule_id FROM findings WHERE id IN (%s)" % ",".join("?" * len(applied_ids)), applied_ids) if applied_ids else []
    types = {}
    for f in fs:
        types[f["rule_id"]] = types.get(f["rule_id"], 0) + 1
    key = "auto_fixed" if method == "auto" else "fixed"
    snap = loads(run["rule_snapshot"], {})
    return {"run_code": run["run_code"], "document_ref": run["document_id"], "ruleset_version": snap.get("label"),
            "counts": {key: len(applied_ids)}, "error_types": types, "approver": actor,
            "method": method if method in ("confirm", "bulk", "auto", "manual_edited") else "confirm"}


def edit_payload(run, document_id, rule_ids, method, actor):
    """작업 화면 수정(카드 수정·자동 수정·되돌리기)용: 룰별 건수만."""
    types = {}
    for r in rule_ids:
        if r:
            types[r] = types.get(r, 0) + 1
    key = "auto_fixed" if method == "auto" else "fixed"
    out = {"document_ref": document_id, "counts": {key: len(rule_ids)}, "error_types": types, "approver": actor,
           "method": method}
    if run:
        out["run_code"] = run["run_code"]
        out["ruleset_version"] = loads(run["rule_snapshot"], {}).get("label")
    return out


def rule_applied_payload(version, changed_rules, rule_versions, approver, method, params_changed):
    return {"tax_year": version["tax_year"], "ruleset_version": version["label"],
            "rule_versions": {r: rule_versions.get(r, 1) for r in changed_rules},
            "counts": {"params_changed": params_changed}, "approver": approver, "method": method}


def history(conn, request_no=None, client_code=None, date_from=None, date_to=None, event_type=None, limit=500):
    sql = ("SELECT o.*, r.client_name FROM esrm_outbox o LEFT JOIN esrm_mock_requests r ON r.request_no=o.request_no WHERE 1=1")
    args = []
    if request_no:
        sql += " AND o.request_no LIKE ?"
        args.append(f"%{request_no}%")
    if client_code:
        sql += " AND (o.client_code=? OR r.client_code=?)"
        args += [client_code, client_code]
    if date_from:
        sql += " AND o.created_at >= ?"
        args.append(date_from)
    if date_to:
        sql += " AND o.created_at <= ?"
        args.append(date_to + " 23:59:59")
    if event_type:
        sql += " AND o.event_type=?"
        args.append(event_type)
    sql += " ORDER BY o.id DESC LIMIT ?"
    args.append(limit)
    out = rows(conn, sql, args)
    for o in out:
        o["payload_obj"] = loads(o["payload"], {})
    return out
