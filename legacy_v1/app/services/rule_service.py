"""기준 룰: 버전 생성·롤백·조회·검증.

룰 내용은 덮어쓰지 않는다. 수정·롤백·모니터링 반영은 모두 새 버전 INSERT이고,
기존 active 행은 status='superseded'로만 바뀐다(DB 트리거로도 강제).
"""
import json

from app.db import dumps, loads, now_str
from app.services import audit_service
from config.settings import SEED_RULES_PATH

OPS = {"<=", "<", ">=", ">", "=="}
CATEGORIES = {"income_deduction", "tax_credit"}
FORMULA_TYPES = {
    "bracket": ["base", "target", "brackets"],
    "per_person": ["amount_per_person", "category"],
    "eligibility": ["field", "op", "value"],
    "age_eligibility": ["field", "by_relation"],
    "rate_limit": ["rate", "category"],
    "diff": ["target", "minuend", "subtrahend"],
    "sum": ["target", "components"],
}
CONTENT_FIELDS = ["item_name", "target_condition", "formula", "tax_year", "effective_date",
                  "source_ref", "source_url", "apply_mode", "is_sample", "needs_interpretation", "keywords"]


def _num_or_null(v):
    return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))


def validate_formula(formula) -> list:
    """산식 JSON 스키마 검증. 오류 메시지 목록을 돌려준다(빈 목록이면 통과)."""
    errs = []
    if not isinstance(formula, dict):
        return ["산식은 JSON 객체여야 합니다."]
    t = formula.get("type")
    if t not in FORMULA_TYPES:
        return [f"알 수 없는 산식 유형: {t} (허용: {', '.join(FORMULA_TYPES)})"]
    for k in FORMULA_TYPES[t]:
        if k not in formula:
            errs.append(f"'{t}' 유형에 필수 키 '{k}'가 없습니다.")
    if errs:
        return errs
    if t == "bracket":
        if not isinstance(formula["brackets"], list) or not formula["brackets"]:
            errs.append("brackets는 1개 이상인 배열이어야 합니다.")
        else:
            for b in formula["brackets"]:
                if not isinstance(b, dict) or not all(_num_or_null(b.get(k)) for k in ("over", "rate", "base_amount")):
                    errs.append("brackets 항목은 over/rate/base_amount 숫자(또는 null)여야 합니다.")
                    break
        if not _num_or_null(formula.get("cap")):
            errs.append("cap은 숫자 또는 null이어야 합니다.")
    elif t == "per_person":
        if not _num_or_null(formula["amount_per_person"]):
            errs.append("amount_per_person은 숫자 또는 null이어야 합니다.")
        if formula["category"] not in CATEGORIES:
            errs.append(f"category는 {CATEGORIES} 중 하나여야 합니다.")
    elif t == "eligibility":
        if formula["op"] not in OPS:
            errs.append(f"op는 {OPS} 중 하나여야 합니다.")
        if not _num_or_null(formula["value"]):
            errs.append("value는 숫자 또는 null이어야 합니다.")
    elif t == "age_eligibility":
        br = formula["by_relation"]
        if not isinstance(br, dict) or not br:
            errs.append("by_relation은 관계별 조건 객체여야 합니다.")
        else:
            for rel, cond in br.items():
                if not isinstance(cond, dict) or cond.get("op") not in OPS or not _num_or_null(cond.get("value")):
                    errs.append(f"by_relation['{rel}']는 op/value를 가져야 합니다.")
    elif t == "rate_limit":
        if not _num_or_null(formula["rate"]) or not _num_or_null(formula.get("cap")):
            errs.append("rate/cap은 숫자 또는 null이어야 합니다.")
        if formula["category"] not in CATEGORIES:
            errs.append(f"category는 {CATEGORIES} 중 하나여야 합니다.")
    elif t == "sum":
        comps = formula["components"]
        if not isinstance(comps, list) or not comps:
            errs.append("components는 1개 이상인 배열이어야 합니다.")
        else:
            for c in comps:
                if not isinstance(c, dict) or not (("col" in c) ^ ("items_category" in c)):
                    errs.append("components 항목은 col 또는 items_category 하나를 가져야 합니다.")
                    break
                if "items_category" in c and c["items_category"] not in CATEGORIES:
                    errs.append(f"items_category는 {CATEGORIES} 중 하나여야 합니다.")
                    break
    return errs


def parse(row) -> dict:
    if row is None:
        return None
    d = dict(row)
    d["formula"] = loads(d.get("formula"), {})
    d["target_condition"] = loads(d.get("target_condition"), {})
    d["keywords"] = loads(d.get("keywords"), [])
    return d


def has_source(rule: dict) -> bool:
    return bool((rule.get("source_url") or "").strip() or (rule.get("source_ref") or "").strip())


def get_active_rules(conn, tax_year: int) -> dict:
    rows = conn.execute("SELECT * FROM rules WHERE status='active' AND tax_year=? ORDER BY rule_id", (tax_year,))
    return {r["rule_id"]: parse(r) for r in rows}


def get_rule(conn, row_id: int):
    return parse(conn.execute("SELECT * FROM rules WHERE id=?", (row_id,)).fetchone())


def get_version(conn, rule_id: str, version: int):
    return parse(conn.execute("SELECT * FROM rules WHERE rule_id=? AND version=?", (rule_id, version)).fetchone())


def get_current(conn, rule_id: str, tax_year: int = None):
    sql = "SELECT * FROM rules WHERE rule_id=? AND status='active'"
    args = [rule_id]
    if tax_year is not None:
        sql += " AND tax_year=?"
        args.append(tax_year)
    sql += " ORDER BY tax_year DESC, version DESC LIMIT 1"
    return parse(conn.execute(sql, args).fetchone())


def get_latest(conn, rule_id: str):
    return parse(conn.execute("SELECT * FROM rules WHERE rule_id=? ORDER BY version DESC LIMIT 1", (rule_id,)).fetchone())


def list_versions(conn, rule_id: str) -> list:
    return [parse(r) for r in conn.execute("SELECT * FROM rules WHERE rule_id=? ORDER BY version DESC", (rule_id,))]


def list_rules(conn, tax_year=None, status=None, sample=None) -> list:
    """rule_id별 대표 행(active 우선, 없으면 최신 버전) 목록."""
    out = []
    ids = [r["rule_id"] for r in conn.execute("SELECT DISTINCT rule_id FROM rules ORDER BY rule_id")]
    for rid in ids:
        versions = list_versions(conn, rid)
        rows = [v for v in versions if v["status"] == "active"] or versions[:1]
        for r in rows:
            if tax_year and r["tax_year"] != int(tax_year):
                continue
            if status and r["status"] != status:
                continue
            if sample in ("0", "1") and r["is_sample"] != int(sample):
                continue
            r["version_count"] = len(versions)
            r["pending_count"] = sum(1 for v in versions if v["status"] == "pending_approval")
            out.append(r)
    return out


def create_version(conn, rule_id: str, fields: dict, actor: str, origin: str,
                   origin_ref=None, change_note: str = "", status: str = "active",
                   approver: str = None, verified: bool = False, commit: bool = True) -> dict:
    """새 버전 생성. status='active'면 같은 (rule_id, tax_year)의 기존 active를 superseded로 바꾼다."""
    base = get_latest(conn, rule_id)
    data = {k: (base or {}).get(k) for k in CONTENT_FIELDS}
    data.update({k: v for k, v in fields.items() if k in CONTENT_FIELDS})
    if not data.get("item_name"):
        raise ValueError("항목명은 필수입니다.")
    errs = validate_formula(data.get("formula"))
    if errs:
        raise ValueError("; ".join(errs))
    data["tax_year"] = int(data["tax_year"])
    if data.get("apply_mode") not in ("auto", "admin_approval"):
        data["apply_mode"] = "auto"
    version = (base["version"] + 1) if base else 1
    ts = now_str()
    if status == "active":
        conn.execute("UPDATE rules SET status='superseded' WHERE rule_id=? AND tax_year=? AND status='active'",
                     (rule_id, data["tax_year"]))
    cur = conn.execute(
        """INSERT INTO rules(rule_id, version, item_name, target_condition, formula, tax_year, effective_date,
               source_ref, source_url, status, apply_mode, approver, approved_at, is_sample, needs_interpretation,
               keywords, verified_at, change_note, origin, origin_ref, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (rule_id, version, data["item_name"], dumps(data.get("target_condition") or {}), dumps(data["formula"]),
         data["tax_year"], data.get("effective_date"), data.get("source_ref"), data.get("source_url"), status,
         data["apply_mode"], approver if status == "active" else None, ts if status == "active" and approver else None,
         int(bool(data.get("is_sample"))), int(bool(data.get("needs_interpretation"))),
         dumps(data.get("keywords") or []), ts if verified else None, change_note, origin, origin_ref, ts),
    )
    new = get_rule(conn, cur.lastrowid)
    action = {"manual_edit": "RULE_CREATE_VERSION", "rollback": "RULE_ROLLBACK", "seed": "RULE_SEED"}.get(origin, "RULE_CREATE_VERSION")
    if origin == "monitor":
        action = "RULE_APPLY_AUTO" if status == "active" else "RULE_APPLY_PENDING"
    audit_service.log(conn, actor, action, "rule", f"{rule_id} v{version}",
                      {"status": status, "tax_year": data["tax_year"], "note": change_note, "origin_ref": origin_ref},
                      commit=False)
    if commit:
        conn.commit()
    return new


def rollback(conn, rule_id: str, to_version: int, actor: str) -> dict:
    target = get_version(conn, rule_id, to_version)
    if not target:
        raise ValueError("되돌릴 버전이 없습니다.")
    fields = {k: target[k] for k in CONTENT_FIELDS}
    return create_version(conn, rule_id, fields, actor, origin="rollback", origin_ref=target["id"],
                          change_note=f"v{to_version}(으)로 롤백", approver=actor,
                          verified=bool(target.get("verified_at")))


def approve_pending(conn, row_id: int, actor: str) -> dict:
    r = get_rule(conn, row_id)
    if not r or r["status"] != "pending_approval":
        raise ValueError("승인 대기 상태의 룰이 아닙니다.")
    ts = now_str()
    conn.execute("UPDATE rules SET status='superseded' WHERE rule_id=? AND tax_year=? AND status='active'",
                 (r["rule_id"], r["tax_year"]))
    conn.execute("UPDATE rules SET status='active', approver=?, approved_at=? WHERE id=?", (actor, ts, row_id))
    audit_service.log(conn, actor, "RULE_APPLY_APPROVED", "rule", f"{r['rule_id']} v{r['version']}", {"tax_year": r["tax_year"]},
                      commit=False)
    conn.commit()
    return get_rule(conn, row_id)


def reject_pending(conn, row_id: int, actor: str):
    r = get_rule(conn, row_id)
    if not r or r["status"] != "pending_approval":
        raise ValueError("승인 대기 상태의 룰이 아닙니다.")
    conn.execute("UPDATE rules SET status='draft' WHERE id=?", (row_id,))
    audit_service.log(conn, actor, "RULE_APPLY_REJECTED", "rule", f"{r['rule_id']} v{r['version']}", None, commit=False)
    conn.commit()


def diff_versions(a: dict, b: dict) -> list:
    """두 버전 간 변경 필드 목록 [(필드, 이전, 이후)]."""
    out = []
    if not a or not b:
        return out
    for k in CONTENT_FIELDS:
        va, vb = a.get(k), b.get(k)
        if va != vb:
            fmt = lambda v: json.dumps(v, ensure_ascii=False, sort_keys=True) if isinstance(v, (dict, list)) else ("" if v is None else str(v))
            out.append((k, fmt(va), fmt(vb)))
    return out


def seed(conn, demo: bool = False, actor: str = "system") -> int:
    """시드 룰 입력(이미 있으면 건너뜀). demo=True면 수치가 없는 합계 산식 룰(R-012~R-014)을
    시연용으로 '검증 완료' 처리해 자동 수정 시연이 가능하게 한다."""
    if conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0]:
        return 0
    seed_data = json.loads(SEED_RULES_PATH.read_text(encoding="utf-8"))
    year = seed_data["tax_year"]
    n = 0
    for r in seed_data["rules"]:
        structural = r["formula"]["type"] in ("sum", "diff")
        verified = demo and structural
        fields = {
            "item_name": r["item_name"], "target_condition": r.get("target_condition", {}), "formula": r["formula"],
            "tax_year": year, "effective_date": f"{year}-01-01",
            "source_ref": seed_data["default_source_ref"], "source_url": seed_data["default_source_url"],
            "apply_mode": "auto", "is_sample": 0 if verified else 1,
            "needs_interpretation": r.get("needs_interpretation", 0), "keywords": r.get("keywords", []),
        }
        create_version(conn, r["rule_id"], fields, actor, origin="seed",
                       change_note="시드(샘플값·검증 필요)" if not verified else "시드(시연용 검증 처리: 수치 없는 합계 산식)",
                       approver="system", commit=False)
        if verified:
            # 시연용: 검증 이력이 충분한 것으로 간주(귀속연도 초)
            conn.execute("UPDATE rules SET verified_at=? WHERE rule_id=? AND version=1", (f"{year}-01-01 00:00:00", r["rule_id"]))
        n += 1
    conn.commit()
    return n
