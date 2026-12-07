"""회귀 테스트: ① 룰별 골든 케이스 ② 고정 샘플 문서 결과 해시 ③ 파라미터 형식·범위.

변경으로 결과가 달라지는 케이스는 실패로 본다. 관리자가 변경안에 '기대 결과 갱신'으로 명시한 케이스만 통과로 인정하고,
기준이 활성화되면 그 케이스의 기대 결과를 실제 결과로 갱신한다.
"""
from app.db import dumps, loads, now_str, one, rows
from app.services import audit
from app.services.inspection import engine
from app.services.inspection.document import document_from_dict, parse_workbook
from app.services.ruleset import versions
from config.settings import REGRESSION_DOCS_DIR, load_config


def _rule_findings(case, params, meta, rv, rmeta, prior):
    doc = document_from_dict(case["data"], case["tax_year"])
    fs = engine.evaluate(doc, params, meta, rv, rmeta, prior_params=prior, other_dependents={})
    return sorted([[f["cell"], f["suggested"]] for f in fs if f["rule_id"] == case["rule_id"]], key=lambda x: (x[0], str(x[1])))


def actual_for(conn, case_row, params, meta, rv, rmeta, prior):
    inp = loads(case_row["input"], {})
    if case_row["kind"] == "rule":
        return {"findings": _rule_findings({"data": inp, "tax_year": case_row["tax_year"], "rule_id": case_row["rule_id"]},
                                           params, meta, rv, rmeta, prior)}
    path = REGRESSION_DOCS_DIR / inp["file"]
    doc = parse_workbook(path, case_row["tax_year"])
    fs = engine.evaluate(doc, params, meta, rv, rmeta, prior_params=prior, other_dependents={})
    return {"hash": engine.result_hash(fs), "count": len(fs)}


def check_param_spec(params):
    spec = load_config("param_spec")
    errors = []
    for rid, kv in params.items():
        for k, v in kv.items():
            s = spec.get(k)
            if not s:
                continue
            t = s["type"]
            vals = []
            if t in ("number", "integer"):
                if isinstance(v, bool) or not isinstance(v, (int, float)) or (t == "integer" and not float(v).is_integer()):
                    errors.append(f"{rid}.{k}: {t} 형식이 아닙니다")
                    continue
                vals = [v]
            elif t == "map_number":
                if not isinstance(v, dict):
                    errors.append(f"{rid}.{k}: 항목별 숫자 맵이어야 합니다")
                    continue
                for ik, iv in v.items():
                    if isinstance(iv, bool) or not isinstance(iv, (int, float)):
                        errors.append(f"{rid}.{k}.{ik}: 숫자가 아닙니다")
                    else:
                        vals.append(iv)
            elif t == "brackets":
                if not isinstance(v, list) or not v:
                    errors.append(f"{rid}.{k}: 구간표(목록)여야 합니다")
                    continue
                prev = None
                for i, b in enumerate(v):
                    if not isinstance(b, dict) or any(isinstance(b.get(x), bool) or not isinstance(b.get(x), (int, float))
                                                      for x in ("over", "base", "rate")):
                        errors.append(f"{rid}.{k}[{i}]: over·base·rate 숫자가 필요합니다")
                        break
                    if prev is not None and b["over"] <= prev:
                        errors.append(f"{rid}.{k}[{i}]: 구간 시작값이 오름차순이 아닙니다")
                    prev = b["over"]
            elif t == "object" and not isinstance(v, dict):
                errors.append(f"{rid}.{k}: 객체여야 합니다")
            elif t == "array" and not isinstance(v, list):
                errors.append(f"{rid}.{k}: 배열이어야 합니다")
            for x in vals:
                if "min" in s and x < s["min"]:
                    errors.append(f"{rid}.{k}: {x} < 최소 {s['min']}")
                if "max" in s and x > s["max"]:
                    errors.append(f"{rid}.{k}: {x} > 최대 {s['max']}")
    return errors


def cases_for(conn, tax_year):
    return rows(conn, "SELECT * FROM regression_cases WHERE active=1 AND tax_year=? ORDER BY case_key", (tax_year,))


def run(conn, candidate_version_id, proposal_id=None, accepted=(), actor="system"):
    """→ regression_runs dict (status passed|failed)"""
    v = versions.get_version(conn, candidate_version_id)
    params, meta, rv = versions.load_snapshot(conn, candidate_version_id)
    rmeta = engine.rules_meta(conn)
    prior = versions.prior_active_params(conn, v["tax_year"])
    accepted = set(accepted or ())
    failures, total, passed, acc = [], 0, 0, 0
    for err in check_param_spec(params):
        total += 1
        failures.append({"key": "param_spec", "kind": "spec", "expected": "형식·범위 충족", "actual": err, "accepted": False})
    for c in cases_for(conn, v["tax_year"]):
        total += 1
        try:
            actual = actual_for(conn, c, params, meta, rv, rmeta, prior)
        except Exception as e:  # 문서 누락 등
            failures.append({"key": c["case_key"], "kind": c["kind"], "expected": loads(c["expected"]), "actual": f"실행 오류: {e}", "accepted": False})
            continue
        expected = loads(c["expected"], {})
        same = (actual.get("findings") == expected.get("findings")) if c["kind"] == "rule" else (actual.get("hash") == expected.get("hash"))
        if same:
            passed += 1
        elif c["case_key"] in accepted:
            passed += 1
            acc += 1
            failures.append({"key": c["case_key"], "kind": c["kind"], "expected": expected, "actual": actual, "accepted": True,
                             "name": c["name"]})
        else:
            failures.append({"key": c["case_key"], "kind": c["kind"], "expected": expected, "actual": actual, "accepted": False,
                             "name": c["name"]})
    hard = [f for f in failures if not f["accepted"]]
    status = "passed" if not hard else "failed"
    cur = conn.execute(
        "INSERT INTO regression_runs(proposal_id, candidate_version_id, status, total, passed, failed, accepted, failures, started_at, finished_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (proposal_id, candidate_version_id, status, total, passed, len(hard), acc, dumps(failures), now_str(), now_str()))
    audit.log(conn, actor, "REGRESSION_RUN", "rule_set_version", v["label"],
              {"status": status, "total": total, "failed": len(hard), "accepted": acc})
    return one(conn, "SELECT * FROM regression_runs WHERE id=?", (cur.lastrowid,))


def update_accepted_expectations(conn, regression_run):
    """활성화 후: 승인된 '의도된 변경' 케이스의 기대 결과를 실제 결과로 갱신."""
    for f in loads(regression_run["failures"], []):
        if f.get("accepted") and isinstance(f.get("actual"), dict):
            conn.execute("UPDATE regression_cases SET expected=?, updated_at=? WHERE case_key=?",
                         (dumps(f["actual"]), now_str(), f["key"]))


def rebaseline(conn, tax_year, version_id):
    """시드·신규 케이스의 기대 결과를 지정 버전 기준으로 계산(최초 1회)."""
    params, meta, rv = versions.load_snapshot(conn, version_id)
    rmeta = engine.rules_meta(conn)
    prior = versions.prior_active_params(conn, tax_year)
    for c in rows(conn, "SELECT * FROM regression_cases WHERE tax_year=? AND expected='{}'", (tax_year,)):
        try:
            actual = actual_for(conn, c, params, meta, rv, rmeta, prior)
        except FileNotFoundError:
            continue
        conn.execute("UPDATE regression_cases SET expected=?, updated_at=? WHERE id=?", (dumps(actual), now_str(), c["id"]))
