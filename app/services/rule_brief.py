"""우측 하단 [기준] 패널: 지금 보는 자료에서 꼭 알아야 할 세법 기준을 한눈에.

- 문서를 열어 둔 화면: 이 파일에서 실제로 걸린 룰만 묶어 기준값·전년 대비 변경·근거·걸린 건수, 이 문서에 영향을 줄 수 있는 진행 중 개정.
- 그 밖의 화면: 기준 확인 필요 항목과 최근 자동 반영된 변경.
판정은 하지 않고 기준 DB와 이슈 상태만 읽는다.
"""
from app.db import loads, one, rows
from app.services import issues
from app.services.ruleset import versions

CAT = {"CARD": "신용카드", "DON": "기부금", "EDU": "교육비", "INS": "보험료", "MED": "의료비"}
LABEL = {
    "dep_income_limit": "연간 소득금액 한도", "dep_wage_only_limit": "근로소득만 있을 때 총급여 한도",
    "age_child_max": "자녀 나이 상한", "age_parent_min": "부모 나이 하한", "age_sibling_max": "형제자매 나이 상한(이하)",
    "age_sibling_min": "형제자매 나이 하한(이상)", "senior_age_min": "경로우대 나이", "caps": "공제 한도",
    "rates": "공제율", "yoy_threshold_gross": "총급여 급변 기준", "yoy_threshold_tax": "세액 급변 기준",
    "earned_ded_cap": "근로소득공제 한도", "basic_amount": "기본공제(1명)", "additional_amounts": "추가공제(1명)",
    "child_credit_amounts": "자녀 수별 공제액", "child_credit_extra": "2명 초과 1명당", "child_min_age": "공제 대상 최소 나이",
    "earned_ded_brackets": "근로소득공제 구간", "tax_rate_brackets": "세율 구간", "earned_credit_brackets": "근로소득세액공제 구간",
    "earned_credit_limits": "근로소득세액공제 한도 구간", "cohabit_required": "동거 필요 관계", "relation_codes": "관계 코드",
    "deduction_target_policy": "가족 지출 공제 요건", "child_relations": "자녀로 보는 관계",
}
EXTRA = {"disabled": "장애인", "senior": "경로우대", "single_parent": "한부모", "woman": "부녀자"}


def _won(n):
    if isinstance(n, (int, float)) and not isinstance(n, bool):
        if n >= 10000 and n % 10000 == 0:
            return f"{int(n // 10000):,}만"
        return f"{n:,}" if float(n).is_integer() else str(n)
    return str(n)


def fmt(key, value, unit):
    """기준값을 사람이 읽기 좋게. 표 형태(구간·코드)는 개수만 보이고 기준 DB에서 본다."""
    unit = unit or ""
    if isinstance(value, bool):
        return "예" if value else "아니오"
    if isinstance(value, (int, float)):
        if unit == "비율":
            return f"{value * 100:g}%"
        if unit.startswith("원"):
            return _won(value) + "원" + unit[1:]
        return f"{_won(value)}{unit}"
    if isinstance(value, dict) and value and all(isinstance(v, (int, float)) for v in value.values()):
        names = {**CAT, **EXTRA}
        if key == "child_credit_amounts":
            return " · ".join(f"{k}명 {_won(v)}원" for k, v in value.items())
        if unit == "비율" or key == "rates":
            return " · ".join(f"{names.get(k, k)} {v * 100:g}%" for k, v in value.items())
        return " · ".join(f"{names.get(k, k)} {_won(v)}원" for k, v in value.items())
    if isinstance(value, list) and value and isinstance(value[0], dict):
        return f"구간 {len(value)}개"
    if isinstance(value, (list, dict)):
        return f"코드 {len(value)}개"
    return str(value)


def _doc_version(conn, document):
    r = one(conn, "SELECT rule_set_version_id FROM inspection_runs WHERE document_id=? ORDER BY id DESC LIMIT 1", (document["id"],))
    return versions.get_version(conn, r["rule_set_version_id"]) if r else versions.active_version(conn, document["tax_year"])


def for_document(conn, document):
    """→ {version, newer, rules:[{rule_id,name,open,done,params:[{label,value,prev,changed}],source_ref}], amendments:[...]}"""
    v = _doc_version(conn, document)
    if not v:
        return None
    params, meta, _rv = versions.load_snapshot(conn, v["id"])
    prev_v = versions.active_version(conn, document["tax_year"] - 1)
    prev = versions.load_snapshot(conn, prev_v["id"])[0] if prev_v else {}
    unfinished = sorted(issues.UNFINISHED)
    counts = {}
    for r in rows(conn, "SELECT rule_id, status FROM issues WHERE document_id=? AND rule_id<>?", (document["id"], issues.CORRECTION_RULE)):
        c = counts.setdefault(r["rule_id"], {"open": 0, "done": 0})
        c["open" if r["status"] in unfinished else "done"] += 1
    names = {r["rule_id"]: dict(r) for r in rows(conn, "SELECT rule_id, name, description, source_ref FROM rules")}
    out = []
    for rid, c in counts.items():
        ps = []
        for key, val in sorted(params.get(rid, {}).items()):
            m = meta.get((rid, key))
            unit = m["unit"] if m else ""
            before = prev.get(rid, {}).get(key)
            ps.append({"label": LABEL.get(key, key), "value": fmt(key, val, unit), "complex": isinstance(val, (list, dict)) and
                       fmt(key, val, unit).startswith(("구간", "코드")),
                       "prev": fmt(key, before, unit) if before is not None and before != val else None,
                       "sample": bool(m and m["is_sample"])})
        src = next((meta[(rid, k)]["source_ref"] for k in params.get(rid, {}) if meta.get((rid, k)) and meta[(rid, k)]["source_ref"]),
                   names.get(rid, {}).get("source_ref") or "")
        out.append({"rule_id": rid, "name": names.get(rid, {}).get("name", rid), "open": c["open"], "done": c["done"],
                    "params": [p for p in ps if not p["complex"]], "tables": [p["label"] for p in ps if p["complex"]],
                    "changed": any(p["prev"] for p in ps), "source_ref": src,
                    # 세법 기준이 아니라 양식·합계·산식 점검(근거가 양식 정의)인 룰은 아래 한 칸으로 묶는다
                    "form": src.startswith("MVP") or not (src or ps)})
    out.sort(key=lambda r: (-r["open"], -r["changed"], r["rule_id"]))
    rule_ids = set(counts)
    newer = rows(conn, "SELECT label FROM rule_set_versions WHERE tax_year=? AND status IN ('active','superseded') AND id>? ORDER BY id",
                 (document["tax_year"], v["id"]))
    return {"version": v["label"], "tax_year": document["tax_year"], "prev_label": prev_v["label"] if prev_v else None,
            "newer": [r["label"] for r in newer], "rules": [r for r in out if not r["form"]], "checks": [r for r in out if r["form"]], "amendments": amendments(conn, rule_ids, document["tax_year"])}


def amendments(conn, rule_ids=None, tax_year=None):
    """진행 중(종결 아님) 개정. rule_ids를 주면 그 룰에 걸리는 것만, 아니면 전부."""
    from app.services import impact
    out = []
    for it in rows(conn, "SELECT * FROM amendment_items WHERE stage<>'closed' ORDER BY updated_at DESC"):
        it = dict(it)
        if impact.tracker_history_only(it):
            continue
        ty = it["tax_year"] or it["tax_year_suggested"]
        if tax_year and ty and int(ty) != int(tax_year):
            continue
        links = {r["rule_id"] for r in rows(conn, "SELECT rule_id FROM amendment_rule_links WHERE item_id=?", (it["id"],))}
        hit = sorted(links & rule_ids) if rule_ids is not None else sorted(links)
        if rule_ids is not None and not hit:
            continue
        st = impact.system_status(conn, it)
        out.append({"id": it["id"], "title": it["title"], "stage": it["stage"], "status": st.get("label") or st["key"],
                    "status_key": st["key"], "hold": it["hold_reason"], "rules": hit, "tax_year": ty})
    return out


def overview(conn, user):
    """문서를 열지 않은 화면: 기준 확인 필요 + 최근 자동 반영 + 진행 중 개정."""
    from app.services import access, admin_home, notify
    checks = admin_home.standards(conn) if access.can_decide(conn, user) else []
    applied = [{"title": n["title"], "sub": (n["body"] or "")[:90], "link": n["link"], "when": n["created_at"][:16]}
               for n in notify.list_for(conn, user, kind="auto_applied", limit=3)]
    return {"checks": checks, "applied": applied, "amendments": amendments(conn)}


def counts(conn, user, brief=None):
    """버튼 숫자: 문서 화면은 '고칠 것이 남은 룰 수', 그 밖은 '확인 필요 수'."""
    if brief:
        return sum(1 for r in brief["rules"] if r["open"])
    return len(overview(conn, user)["checks"])
