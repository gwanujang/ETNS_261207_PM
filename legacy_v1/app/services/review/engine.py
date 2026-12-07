"""검수 엔진: 4종 검수 실행·정렬·해시·저장."""
import hashlib
import json
from datetime import date

from app.db import dumps, now_str
from app.services import audit_service, rule_service, settings_service
from app.services.review import checks_anomaly, checks_calc, checks_input, checks_rule, explain, policy
from app.services.review.common import Ctx
from app.services.review.xlsx_reader import TemplateError, load_template, read_workbook
from config.settings import to_rel

TYPE_ORDER = {"CALC": 0, "RULE": 1, "INPUT": 2, "ANOMALY": 3}
HASH_FIELDS = ["check_type", "sheet", "cell", "error_code", "rule_id", "rule_version",
               "current_value", "suggested_value", "impact_amount", "confidence"]


def _col_index(cell: str) -> int:
    n = 0
    for ch in cell:
        if ch.isalpha():
            n = n * 26 + (ord(ch.upper()) - 64)
    return n


def run_checks(data: dict, rules: dict, tax_year: int, settings: dict, template: dict) -> list:
    """순수 함수: 같은 data·rules·settings면 항상 같은 결과."""
    ctx = Ctx(data=data, rules=rules, tax_year=tax_year, settings=settings, template=template)
    checks_calc.run(ctx)
    checks_rule.run(ctx)
    checks_input.run(ctx)
    checks_anomaly.run(ctx)
    order = {name: i for i, name in enumerate(data.get("order", []))}
    fs = ctx.findings
    fs.sort(key=lambda f: (order.get(f["sheet"], 99), f["row"], _col_index(f["cell"]),
                           TYPE_ORDER[f["check_type"]], f["error_code"]))
    # 같은 셀·같은 코드 중복 제거(결정적)
    out, seen = [], set()
    for f in fs:
        k = (f["sheet"], f["cell"], f["error_code"], f["rule_id"])
        if k in seen:
            continue
        seen.add(k)
        out.append(f)
    for i, f in enumerate(out, 1):
        f["seq"] = i
    return out


def result_hash(findings: list, snapshot: dict) -> str:
    payload = {"findings": [{k: f.get(k) for k in HASH_FIELDS} for f in findings], "rules": snapshot}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def review_file(path, tax_year: int, rules: dict, settings: dict, template: dict = None):
    template = template or load_template()
    data = read_workbook(path, template)
    findings = run_checks(data, rules, tax_year, settings, template)
    snapshot = {rid: r["version"] for rid, r in sorted(rules.items())}
    return findings, snapshot, result_hash(findings, snapshot)


def run_review(conn, file_path, original_filename: str, run_code: str, tax_year: int, actor: str,
               today: date = None) -> int:
    """업로드된 파일을 검수하고 결과를 저장. run id 반환."""
    settings = settings_service.typed(conn)
    template = load_template()
    sha = hashlib.sha256(open(file_path, "rb").read()).hexdigest()
    rules = rule_service.get_active_rules(conn, tax_year)
    ts = now_str()
    cur = conn.execute(
        """INSERT INTO review_runs(run_code, original_filename, stored_path, file_sha256, tax_year, status, created_at)
           VALUES (?,?,?,?,?,?,?)""", (run_code, original_filename, to_rel(file_path), sha, tax_year, "running", ts))
    run_id = cur.lastrowid
    try:
        findings, snapshot, rhash = review_file(file_path, tax_year, rules, settings, template)
    except TemplateError as e:
        conn.execute("UPDATE review_runs SET status='failed', status_message=? WHERE id=?",
                     ("양식 불일치: " + "; ".join(e.problems), run_id))
        audit_service.log(conn, actor, "REVIEW_RUN", "review_run", run_id,
                          {"file": original_filename, "problems": e.problems}, result="error", commit=False)
        conn.commit()
        return run_id
    except Exception as e:
        conn.execute("UPDATE review_runs SET status='failed', status_message=? WHERE id=?",
                     (f"파일을 읽을 수 없습니다: {type(e).__name__}", run_id))
        audit_service.log(conn, actor, "REVIEW_RUN", "review_run", run_id, {"file": original_filename, "error": str(e)[:200]},
                          result="error", commit=False)
        conn.commit()
        return run_id
    personal = template.get("personal_fields", [])
    total_impact = 0
    for f in findings:
        rule = rules.get(f["rule_id"]) if f["rule_id"] else None
        reasons = policy.evaluate(f, rule, settings, personal, today)
        f["requires_confirm"] = 1 if reasons else 0
        f["confirm_reasons"] = reasons
        f["explanation"] = explain.explanation(f, settings["llm_enabled"])
        total_impact += f["impact_amount"] or 0
        conn.execute(
            """INSERT INTO review_findings(run_id, seq, check_type, sheet, cell, row_key, field, error_code, description,
               explanation, rule_id, rule_version, source_ref, source_url, current_value, suggested_value, impact_amount,
               confidence, requires_confirm, confirm_reasons, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (run_id, f["seq"], f["check_type"], f["sheet"], f["cell"], f["row_key"], f["field"], f["error_code"],
             f["description"], f["explanation"], f["rule_id"], f["rule_version"], f["source_ref"], f["source_url"],
             f["current_value"], f["suggested_value"], f["impact_amount"], f["confidence"], f["requires_confirm"],
             dumps(reasons), "pending"))
    conn.execute(
        """UPDATE review_runs SET status='done', rule_snapshot=?, result_hash=?, error_count=?, total_impact=? WHERE id=?""",
        (dumps(snapshot), rhash, len(findings), total_impact, run_id))
    audit_service.log(conn, actor, "REVIEW_RUN", "review_run", run_id,
                      {"file": original_filename, "tax_year": tax_year, "findings": len(findings), "result_hash": rhash[:16]},
                      commit=False)
    conn.commit()
    if settings["fix_mode"] == "auto":
        from app.services.review import fixer
        fixer.auto_fix(conn, run_id)
    return run_id
