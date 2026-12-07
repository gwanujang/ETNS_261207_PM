"""이미 운영 중인 DB에 세액 계산 검증 룰(YE-16~20)을 추가한다(한 번만, 다시 돌려도 안전).

    python scripts/apply_tax_rules.py                 # 로컬 data/app.db
    $env:DATABASE_URL="postgresql://..."; $env:APP_DATA_ROOT="<빈 임시 폴더>"; $env:PII_HMAC_KEY="..."
    python scripts/apply_tax_rules.py                 # Supabase

하는 일(정식 기준 반영 절차를 그대로 탄다):
  1. rules 테이블에 YE-16~20 추가
  2. 회귀 케이스 갱신: 새 룰 골든 케이스 추가, 법정 산식에 맞춘 YE-11·12 케이스 입력 갱신
  3. 귀속연도마다 활성 기준에 새 파라미터(시드 params.json, 샘플값)를 더한 새 버전 생성
  4. 회귀 테스트(위 2의 케이스와 고정 샘플 문서는 '의도된 변경'으로 표시) → 활성화 → 감사 로그·ESRM 기록·알림
     → 영향 문서 재검수
"""
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app.db import connect, dumps, loads, now_str  # noqa: E402
from app.seed import seed_rules  # noqa: E402
from app.services.ruleset import apply, versions  # noqa: E402
from config.settings import DB_PATH, REGRESSION_DOCS_DIR, SEED_DIR  # noqa: E402

NEW_RULES = ("YE-16", "YE-17", "YE-18", "YE-19", "YE-20")
ACTOR = "관리자"


def _seed(name):
    return json.loads((SEED_DIR / name).read_text(encoding="utf-8"))


def refresh_regression_cases(conn):
    """→ 의도된 변경으로 인정할 케이스 키 목록"""
    data = _seed("regression_cases.json")
    accepted = []
    for c in data["cases"]:
        inp = dict(c["data"])
        inp.setdefault("employees", [data["base_employee"]])
        row = conn.execute("SELECT input FROM regression_cases WHERE case_key=?", (c["key"],)).fetchone()
        if row is None:
            conn.execute("INSERT INTO regression_cases(case_key, kind, rule_id, name, tax_year, input, expected, updated_at) "
                         "VALUES (?,?,?,?,?,?,?,?)",
                         (c["key"], "rule", c["rule_id"], c["name"], data["tax_year"], dumps(inp), "{}", now_str()))
            accepted.append(c["key"])
        elif loads(row["input"]) != inp:
            conn.execute("UPDATE regression_cases SET input=?, name=?, updated_at=? WHERE case_key=?",
                         (dumps(inp), c["name"], now_str(), c["key"]))
            accepted.append(c["key"])
    # 고정 샘플 문서는 법정 산식으로 다시 만들었고 새 룰 결과도 더해지므로 기대 해시가 바뀐다
    accepted += [f"doc:{p.name}" for p in sorted(REGRESSION_DOCS_DIR.glob("regression_*.xlsx"))]
    return accepted


def year_changes(year):
    data = _seed("params.json")
    merged = {rid: dict(kv) for rid, kv in data["defaults"].items() if rid in NEW_RULES}
    for rid, kv in data["by_year"].get(str(year), {}).items():
        if rid in NEW_RULES:
            merged.setdefault(rid, {}).update(kv)
    return [{"rule_id": rid, "param_key": k, "value": spec["value"], "unit": spec.get("unit", ""),
             "source_ref": spec.get("source_ref", ""), "source_url": spec.get("source_url", ""),
             "source_doc": "국세청 연말정산 오답노트(샘플)", "is_sample": 1}
            for rid, kv in sorted(merged.items()) for k, spec in sorted(kv.items())]


def main():
    conn = connect(DB_PATH)
    try:
        seed_rules(conn)
        accepted = refresh_regression_cases(conn)
        for year in sorted(versions.tax_years(conn)):
            active = versions.active_version(conn, year)
            if not active:
                continue
            params, _, _ = versions.load_snapshot(conn, active["id"])
            if all(rid in params for rid in NEW_RULES):
                print(f"{year}: 이미 반영됨({active['label']})")
                continue
            vid, changed = versions.create_version(conn, year, "manual", active["id"], year_changes(year),
                                                   approved_by=ACTOR, note="세액 계산 검증 룰 YE-16~20 추가(샘플값, 검증 필요)")
            res = apply.finalize(conn, vid, accepted, ACTOR, method="manual")
            print(f"{year}: {versions.get_version(conn, vid)['label']} {res['status']} 변경 룰 {changed} "
                  f"회귀 {res['regression']['passed']}/{res['regression']['total']} 재검수 {res.get('reinspect')}")
            if res["status"] != "applied":
                conn.rollback()
                sys.exit(f"{year} 반영 실패: {loads(res['regression']['failures'])}")
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
