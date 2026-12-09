"""검수 엔진: 룰 실행 → 신뢰도·근거 부여 → 정렬·해시 → 저장."""
import hashlib
import json
import secrets
from datetime import datetime

from openpyxl.utils import column_index_from_string

from app.adapters.llm import get_client
from app.db import dumps, now_dt, now_str, one, rows
from app.services import audit, esrm_service, privacy, settings_service
from app.services.fixing import safety
from app.services.inspection import explainer
from app.services.inspection.checks import REGISTRY, Context
from app.services.inspection.document import parse_workbook
from app.services.ruleset import versions
from app.db import storage_path
from config.settings import load_config

SHEET_ORDER = {k: i for i, k in enumerate(load_config("xlsx_template")["sheets"])}


def _col_index(cell):
    letters = "".join(ch for ch in cell if ch.isalpha()) or "A"
    try:
        return column_index_from_string(letters)
    except ValueError:
        return 0


def _jsonable(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, (int, float, str)) or v is None:
        return v
    return str(v)


def rules_meta(conn):
    return {r["rule_id"]: r for r in rows(conn, "SELECT * FROM rules")}


def evaluate(doc, params, meta, rule_versions, rmeta, prior_params=None, other_dependents=None):
    """순수 평가: Document + 기준 스냅샷 → 정렬된 finding dict 목록."""
    conf = load_config("confidence")
    personal_cols = set(load_config("xlsx_template")["personal_columns"])
    ctx = Context(doc=doc, params=params, prior_params=prior_params, other_dependents=other_dependents or {},
                  hash_fn=privacy.pii_hash)
    out = []
    for rule_id in sorted(REGISTRY):
        if rule_id not in rmeta:
            continue
        for f in REGISTRY[rule_id](ctx):
            r = rmeta[rule_id]
            refs = [m for m in (meta.get(tuple(k)) for k in f.param_refs) if m]
            primary = [m for m in refs if m["rule_id"] == rule_id] or refs
            is_sample = any(m["is_sample"] for m in refs)
            if refs:
                source_ref = "; ".join(sorted({m["source_ref"] for m in primary if m["source_ref"]}))
                source_url = next((m["source_url"] for m in primary if m["source_url"]), "")
                missing_source = any(not (m["source_ref"] or "").strip() for m in refs)
            else:
                source_ref, source_url = r["source_ref"] or "", ""
                missing_source = not source_ref.strip()
            score = r["base_confidence"] * (conf["missing_field_factor"] ** f.missing)
            if is_sample:
                score = min(score, conf["sample_param_cap"])
            score = round(score, 2)
            grade = "high" if score >= conf["grades"]["high"] else "medium" if score >= conf["grades"]["medium"] else "low"
            suggested, reason = f.suggested, f.no_suggestion_reason
            if missing_source and suggested is not None:
                suggested, reason = None, "근거 출처가 비어 있어 수정 제안을 만들지 않았습니다(근거 확인 필요)"
            d = {
                "rule_id": rule_id, "rule_version": rule_versions.get(rule_id, 1),
                "sheet_key": f.row.sheet_key, "sheet": f.sheet, "cell": f.cell, "row": f.row.row,
                "column_key": f.column_key, "row_key_masked": privacy.mask_empno(f.row.text("emp_no")),
                "emp_hash": privacy.pii_hash_text(f.row.text("emp_no"))[:16] if f.row.text("emp_no") else None,
                "related": f.related, "vars": {k: _jsonable(v) if not isinstance(v, list) else v for k, v in f.vars.items()},
                "param_refs": [list(k) for k in f.param_refs],
                "source_ref": source_ref, "source_url": source_url,
                "current": _jsonable(f.current), "suggested": _jsonable(suggested),
                "impact": None if f.impact is None else int(f.impact),
                "score": score, "grade": grade, "is_sample": is_sample,
                "personal": f.column_key in personal_cols, "reason": reason,
                "is_eligibility": bool(r["is_eligibility"]), "auto_fixable": bool(r["auto_fixable"]),
            }
            d["description"] = explainer.template_text(d)
            out.append(d)
    out.sort(key=lambda d: (SHEET_ORDER.get(d["sheet_key"], 99), d["row"], _col_index(d["cell"]), d["rule_id"],
                            str(d["vars"].get("kind", ""))))
    return out


def result_hash(findings):
    norm = [[f["rule_id"], f["sheet"], f["cell"], f["current"], f["suggested"]] for f in findings]
    return hashlib.sha256(json.dumps(norm, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def finding_key(f):
    return (f["rule_id"], f["cell"], str(f.get("suggested_value", f.get("suggested"))))


def other_dependents(conn, client_code, tax_year, document_id):
    out = {}
    for r in rows(conn, "SELECT * FROM dependent_index WHERE client_code=? AND tax_year=? AND document_id<>? AND basic_deduction=1 "
                  "AND document_id NOT IN (SELECT id FROM documents WHERE deleted_at IS NOT NULL)",
                  (client_code, tax_year, document_id)):
        out.setdefault(r["dependent_hash"], []).append({"document_id": r["document_id"], "employee_hash": r["employee_hash"]})
    return out


def index_dependents(conn, document, doc):
    conn.execute("DELETE FROM dependent_index WHERE document_id=?", (document["id"],))
    for r in doc.rows("dependents"):
        if r.text("relation") == "0" or not r.text("rrn"):
            continue
        conn.execute("INSERT INTO dependent_index(client_code, tax_year, document_id, employee_hash, dependent_hash, relation_code, basic_deduction) "
                     "VALUES (?,?,?,?,?,?,?)",
                     (document["client_code"], document["tax_year"], document["id"], privacy.pii_hash(r.text("emp_no")),
                      privacy.pii_hash(r.text("rrn")), r.text("relation"), 1 if r.flag("basic") else 0))


def new_run_code():
    return now_dt().strftime("R%Y%m%d-%H%M%S-") + secrets.token_hex(2).upper()


def run_inspection(conn, document_id, actor="system", trigger="upload", parent_run_id=None, version_id=None,
                   record_esrm=True, source_path=None):
    """문서를 검수해 저장(기본은 원본 파일, source_path를 주면 그 파일=작업 사본). → run dict"""
    document = one(conn, "SELECT * FROM documents WHERE id=?", (document_id,))
    version = versions.get_version(conn, version_id) if version_id else versions.active_version(conn, document["tax_year"])
    if version is None:
        raise ValueError(f"{document['tax_year']} 귀속연도의 활성 기준 버전이 없습니다")
    params, meta, rv = versions.load_snapshot(conn, version["id"])
    run_code = new_run_code()
    started = now_str()
    doc = parse_workbook(source_path or storage_path(document["stored_path"]), document["tax_year"])
    findings = evaluate(doc, params, meta, rv, rules_meta(conn),
                        prior_params=versions.prior_active_params(conn, document["tax_year"]),
                        other_dependents=other_dependents(conn, document["client_code"], document["tax_year"], document_id))
    index_dependents(conn, document, doc)
    s = settings_service.get_all(conn)
    llm = get_client(s.get("llm_enabled"), s.get("llm_model"))
    rhash = result_hash(findings)
    cur = conn.execute(
        "INSERT INTO inspection_runs(run_code, document_id, trigger, parent_run_id, rule_set_version_id, rule_snapshot, result_hash, "
        "finding_count, employee_count, status, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_code, document_id, trigger, parent_run_id, version["id"], dumps({"label": version["label"], "rules": rv, "has_sample": any(m["is_sample"] for m in meta.values())}),
         rhash, len(findings), len(doc.rows("employees")), "done", started, now_str()))
    run_id = cur.lastrowid
    ruleset_ctx = safety.ruleset_context(conn, version["id"], meta)
    for seq, f in enumerate(findings, start=1):
        desc, by = explainer.polish(llm, f["description"])
        reasons = safety.exclusion_reasons(f, s, ruleset_ctx)
        conn.execute(
            "INSERT INTO findings(run_id, seq, rule_id, rule_version, sheet, cell, column_key, row_key_masked, related, message_vars, "
            "description, description_by, param_refs, source_ref, source_url, current_value, suggested_value, impact_amount, "
            "confidence_score, confidence_grade, auto_excluded_reasons, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, seq, f["rule_id"], f["rule_version"], f["sheet"], f["cell"], f["column_key"], f["row_key_masked"],
             dumps(f["related"]), dumps({**f["vars"], "_reason": f["reason"]}), desc, by, dumps(f["param_refs"]),
             f["source_ref"], f["source_url"], dumps(f["current"]), dumps(f["suggested"]) if f["suggested"] is not None else None,
             f["impact"], f["score"], f["grade"], dumps(reasons), "pending"))
    run = one(conn, "SELECT * FROM inspection_runs WHERE id=?", (run_id,))
    audit.log(conn, actor, "INSPECTION_RUN", "inspection_run", run_code,
              {"document_id": document_id, "trigger": trigger, "ruleset": version["label"], "findings": len(findings)})
    if record_esrm and trigger != "rule_update":
        esrm_service.record(conn, document["esrm_request_no"], "INSPECTION_COMPLETED",
                            esrm_service.run_payload(conn, run, actor), client_code=document["client_code"])
    return run


def run_findings(conn, run_id):
    return rows(conn, "SELECT * FROM findings WHERE run_id=? ORDER BY seq", (run_id,))


def latest_run(conn, document_id):
    return one(conn, "SELECT * FROM inspection_runs WHERE document_id=? ORDER BY id DESC LIMIT 1", (document_id,))
