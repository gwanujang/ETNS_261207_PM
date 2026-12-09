"""스키마 초기화와 시드(룰 20개, 귀속연도별 샘플 기준, 계정, 모의 ESRM, 출처, 회귀 케이스)."""
import json

from werkzeug.security import generate_password_hash

from app.db import connect, dumps, init_schema, now_str
from app.services.ruleset import regression, versions
from config.settings import REGRESSION_DOCS_DIR, SEED_DIR


def _load(name):
    return json.loads((SEED_DIR / name).read_text(encoding="utf-8"))


def seed_rules(conn):
    for r in _load("rules.json")["rules"]:
        conn.execute("INSERT OR IGNORE INTO rules(rule_id, name, category, description, is_eligibility, auto_fixable, base_confidence, "
                     "source_ref, source_doc) VALUES (?,?,?,?,?,?,?,?,?)",
                     (r["rule_id"], r["name"], r["category"], r["description"], r["is_eligibility"], r["auto_fixable"],
                      r["base_confidence"], r["source_ref"], r["source_doc"]))


def seed_params(conn):
    if conn.execute("SELECT COUNT(*) FROM rule_set_versions").fetchone()[0]:
        return
    data = _load("params.json")
    for year in data["tax_years"]:
        merged = json.loads(json.dumps(data["defaults"]))
        for rid, kv in data["by_year"].get(str(year), {}).items():
            merged.setdefault(rid, {}).update(kv)
        changes = [{"rule_id": rid, "param_key": k, "value": spec["value"], "unit": spec.get("unit", ""),
                    "source_ref": spec.get("source_ref", ""), "source_url": spec.get("source_url", ""),
                    "source_doc": "국세청 연말정산 오답노트(샘플)", "is_sample": 1}
                   for rid, kv in sorted(merged.items()) for k, spec in sorted(kv.items())]
        vid, _ = versions.create_version(conn, year, "seed", None, changes, note="시드(샘플값, 검증 필요)", status="testing")
        conn.execute("UPDATE rule_set_versions SET status='active', activated_at=? WHERE id=?",
                     (data["activated_at"][str(year)], vid))


def seed_users(conn):
    for u in _load("users.json")["users"]:
        conn.execute("INSERT OR IGNORE INTO users(username, display_name, password_hash, role, must_change_pw, created_at) "
                     "VALUES (?,?,?,?,?,?)",
                     (u["username"], u["display_name"], generate_password_hash(u["password"]), u["role"],
                      1 if u.get("must_change", True) else 0, now_str()))
        uid = conn.execute("SELECT id FROM users WHERE username=?", (u["username"],)).fetchone()[0]
        for c in u.get("clients", []):
            conn.execute("INSERT OR IGNORE INTO user_clients(user_id, client_code, granted_by, granted_at) VALUES (?,?,?,?)",
                         (uid, c, "seed", now_str()))


def seed_esrm(conn):
    for r in _load("esrm_mock_requests.json")["requests"]:
        conn.execute("INSERT OR IGNORE INTO esrm_mock_requests(request_no, client_code, client_name, request_type, requested_at, "
                     "requester, assignee, status, due_date, tax_year) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (r["request_no"], r["client_code"], r["client_name"], r["request_type"], r["requested_at"],
                      r["requester"], r["assignee"], r["status"], r["due_date"], r.get("tax_year")))
    conn.execute("INSERT OR IGNORE INTO esrm_mock_requests(request_no, client_code, client_name, request_type, requested_at, status) "
                 "VALUES ('SYS-RULE','SYSTEM','시스템(기준 반영)','기준 DB 반영', ?, '상시')", (now_str(),))


def seed_sources(conn):
    for code, name in (("sample", "샘플 개정 이벤트(가상)"), ("moleg", "법제처 신구법 비교 API"), ("assembly", "국회 의안정보 API")):
        conn.execute("INSERT OR IGNORE INTO law_sources(code, name, enabled) VALUES (?,?,1)", (code, name))


def seed_regression(conn):
    data = _load("regression_cases.json")
    base_emp = data["base_employee"]
    for c in data["cases"]:
        inp = dict(c["data"])
        inp.setdefault("employees", [base_emp])
        conn.execute("INSERT OR IGNORE INTO regression_cases(case_key, kind, rule_id, name, tax_year, input, expected, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (c["key"], "rule", c["rule_id"], c["name"], data["tax_year"], dumps(inp), "{}", now_str()))
    for p in sorted(REGRESSION_DOCS_DIR.glob("regression_*.xlsx")):
        year = int(p.stem.split("_")[1])
        conn.execute("INSERT OR IGNORE INTO regression_cases(case_key, kind, rule_id, name, tax_year, input, expected, updated_at) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (f"doc:{p.name}", "doc", None, f"고정 샘플 문서 {p.name}", year, dumps({"file": p.name}), "{}", now_str()))
    for year in versions.tax_years(conn):
        v = versions.active_version(conn, year)
        if v:
            regression.rebaseline(conn, year, v["id"])


def init_database(db_path):
    conn = connect(db_path)
    try:
        init_schema(conn)
        from app.db import PgConnection
        if isinstance(conn, PgConnection) and conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            return   # 공유 DB(Supabase)는 이미 시드됨: 매 서버 시작마다 다시 돌리지 않는다
        seed_rules(conn)
        seed_params(conn)
        seed_users(conn)
        seed_esrm(conn)
        seed_sources(conn)
        seed_regression(conn)
        conn.commit()
    finally:
        conn.close()
