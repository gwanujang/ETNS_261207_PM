"""기준 DB 버전 관리. 기준 세트(귀속연도별 전체 파라미터 스냅샷) 단위로 버전을 만들고, 룰별 버전도 함께 기록한다.

- 수정은 새 버전 INSERT만. 활성화된 버전의 파라미터는 트리거로 변경 금지.
- 롤백도 새 버전(origin=rollback).
"""
from app.db import dumps, loads, now_str, one, rows


def label_of(tax_year, version_no):
    return f"TY{tax_year}-v{version_no}"


def active_version(conn, tax_year):
    return one(conn, "SELECT * FROM rule_set_versions WHERE tax_year=? AND status='active'", (tax_year,))


def get_version(conn, version_id):
    return one(conn, "SELECT * FROM rule_set_versions WHERE id=?", (version_id,))


def list_versions(conn, tax_year=None):
    if tax_year:
        return rows(conn, "SELECT * FROM rule_set_versions WHERE tax_year=? ORDER BY version_no DESC", (tax_year,))
    return rows(conn, "SELECT * FROM rule_set_versions ORDER BY tax_year DESC, version_no DESC")


def tax_years(conn):
    return [r["tax_year"] for r in conn.execute("SELECT DISTINCT tax_year FROM rule_set_versions ORDER BY tax_year DESC")]


def param_rows(conn, version_id):
    return rows(conn, "SELECT * FROM rule_params WHERE rule_set_version_id=? ORDER BY rule_id, param_key", (version_id,))


def load_snapshot(conn, version_id):
    """→ (params{rule:{key:value}}, meta{(rule,key):{...}}, rule_versions{rule:int})"""
    params, meta, rv = {}, {}, {}
    for p in param_rows(conn, version_id):
        params.setdefault(p["rule_id"], {})[p["param_key"]] = loads(p["value"])
        meta[(p["rule_id"], p["param_key"])] = p
        rv[p["rule_id"]] = max(rv.get(p["rule_id"], 1), p["rule_version"])
    for r in conn.execute("SELECT rule_id FROM rules"):
        rv.setdefault(r["rule_id"], 1)
    return params, meta, rv


def prior_active_params(conn, tax_year):
    v = active_version(conn, tax_year - 1)
    if not v:
        return None
    return load_snapshot(conn, v["id"])[0]


def create_version(conn, tax_year, origin, base_version_id, changes, approved_by=None, note=None,
                   origin_ref=None, status="testing"):
    """base 버전을 복제하고 changes를 반영한 새 버전 생성.

    changes: [{rule_id, param_key, value, source_ref?, source_url?, source_doc?, is_sample?, verified_by?}]
    변경된 룰은 rule_version + 1.
    """
    nxt = conn.execute("SELECT COALESCE(MAX(version_no),0)+1 FROM rule_set_versions WHERE tax_year=?",
                       (tax_year,)).fetchone()[0]
    ts = now_str()
    cur = conn.execute(
        "INSERT INTO rule_set_versions(tax_year, version_no, label, status, origin, origin_ref, approved_by, approved_at, note, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (tax_year, nxt, label_of(tax_year, nxt), status, origin, origin_ref, approved_by,
         ts if approved_by else None, note, ts))
    vid = cur.lastrowid
    base = {(p["rule_id"], p["param_key"]): p for p in param_rows(conn, base_version_id)} if base_version_id else {}
    by_key = {(c["rule_id"], c["param_key"]): c for c in changes}
    changed_rules = set()
    for k, c in by_key.items():
        old = base.get(k)
        if old is None or loads(old["value"]) != c["value"] or c.get("source_ref", old["source_ref"]) != old["source_ref"] \
                or int(c.get("is_sample", old["is_sample"])) != old["is_sample"]:
            changed_rules.add(k[0])
    base_rule_version = {}
    for (rid, _), p in base.items():
        base_rule_version[rid] = max(base_rule_version.get(rid, 1), p["rule_version"])
    keys = sorted(set(base) | set(by_key))
    for k in keys:
        old, c = base.get(k), by_key.get(k)
        rid, pkey = k
        rv = base_rule_version.get(rid, 0) + 1 if rid in changed_rules else base_rule_version.get(rid, 1)
        if c is None:
            vals = (old["value"], old["unit"], old["source_ref"], old["source_url"], old["source_doc"],
                    old["is_sample"], old["verified_by"], old["verified_at"], old["changed_at"])
        else:
            sample = int(c.get("is_sample", old["is_sample"] if old else 1))
            vals = (dumps(c["value"]), c.get("unit", old["unit"] if old else ""),
                    c.get("source_ref", old["source_ref"] if old else ""),
                    c.get("source_url", old["source_url"] if old else ""),
                    c.get("source_doc", old["source_doc"] if old else ""),
                    sample, c.get("verified_by") if not sample else None, ts if not sample else None,
                    old["changed_at"] if old else None)
        conn.execute(
            "INSERT INTO rule_params(rule_set_version_id, rule_id, rule_version, param_key, value, unit, source_ref, source_url, "
            "source_doc, is_sample, verified_by, verified_at, changed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (vid, rid, rv, pkey, *vals))
    return vid, sorted(changed_rules)


def changed_rules_between(conn, old_version_id, new_version_id):
    if not old_version_id:
        return sorted({p["rule_id"] for p in param_rows(conn, new_version_id)})
    pa, _, a = load_snapshot(conn, old_version_id)
    pb, _, b = load_snapshot(conn, new_version_id)
    # 룰 버전이 바뀌었거나, 기준값이 한쪽에만 있는 룰(새로 추가·삭제된 룰)
    return sorted(r for r in set(a) | set(b) if a.get(r) != b.get(r) or (r in pa) != (r in pb))


def activate(conn, version_id, actor="system"):
    """버전을 active로. 이전 active는 superseded. → (이전 active id, 변경된 룰 목록)"""
    v = get_version(conn, version_id)
    prev = active_version(conn, v["tax_year"])
    changed = changed_rules_between(conn, prev["id"] if prev else None, version_id)
    ts = now_str()
    # 아직 testing 상태라 파라미터 수정 가능: 바뀐 룰의 변경 시각 기록(최근 변경 보호 기준)
    if prev:
        for rid in changed:
            conn.execute("UPDATE rule_params SET changed_at=? WHERE rule_set_version_id=? AND rule_id=?",
                         (ts, version_id, rid))
        conn.execute("UPDATE rule_set_versions SET status='superseded' WHERE id=?", (prev["id"],))
    conn.execute("UPDATE rule_set_versions SET status='active', activated_at=? WHERE id=?", (ts, version_id))
    return (prev["id"] if prev else None), changed


def diff(conn, a_id, b_id):
    a = {(p["rule_id"], p["param_key"]): p for p in param_rows(conn, a_id)}
    b = {(p["rule_id"], p["param_key"]): p for p in param_rows(conn, b_id)}
    out = []
    for k in sorted(set(a) | set(b)):
        pa, pb = a.get(k), b.get(k)
        va, vb = (loads(pa["value"]) if pa else None), (loads(pb["value"]) if pb else None)
        sa, sb = (pa["is_sample"] if pa else None), (pb["is_sample"] if pb else None)
        ra, rb = (pa["source_ref"] if pa else None), (pb["source_ref"] if pb else None)
        if va != vb or sa != sb or ra != rb:
            out.append({"rule_id": k[0], "param_key": k[1], "before": va, "after": vb,
                        "before_sample": sa, "after_sample": sb, "before_ref": ra, "after_ref": rb,
                        "rule_version_before": pa["rule_version"] if pa else None,
                        "rule_version_after": pb["rule_version"] if pb else None})
    return out


def replaced_blocked_ids(conn):
    """차단됐지만 더 이상 조치할 필요 없는 버전: 같은 변경안을 다시 승인해 다른 버전으로 대체됐거나,
    변경안이 반영·반려로 끝난 경우."""
    return {r["id"] for r in conn.execute(
        "SELECT v.id FROM rule_set_versions v JOIN rule_change_proposals p ON p.id=v.origin_ref "
        "WHERE v.status='blocked' AND v.origin IN ('proposal','auto_apply') AND "
        "((p.result_version_id IS NOT NULL AND p.result_version_id<>v.id) OR p.status IN ('applied','rejected'))")}


def open_blocked(conn):
    """조치가 필요한 차단 버전 중 변경안에서 처리하지 않는 것(롤백·수동 등). 변경안으로 만든 차단은 변경안 항목 하나로 보인다."""
    done = replaced_blocked_ids(conn)
    return [v for v in rows(conn, "SELECT * FROM rule_set_versions WHERE status='blocked' ORDER BY id DESC")
            if v["id"] not in done and v["origin"] not in ("proposal", "auto_apply")]


def change_title(conn, version):
    """기준 버전 → 사람이 읽는 변경 이름(개정 제목의 ' - ' 뒤). 개정에서 온 게 아니면 버전 이름."""
    if version["origin"] in ("proposal", "auto_apply") and version["origin_ref"]:
        r = one(conn, "SELECT i.title FROM rule_change_proposals p JOIN amendment_items i ON i.id=p.item_id WHERE p.id=?",
                (version["origin_ref"],))
        if r and r["title"]:
            return r["title"].split(" - ", 1)[-1].strip()
    if version["origin"] == "rollback":
        note = version.get("note") or ""
        return "반영 취소" if "반영 취소" in note else f"{version['label']}(되돌림)"
    return f"{version['label']} 기준"


def doc_change(conn, document_id):
    """문서에 가장 최근 영향을 준 기준 변경 → {title, auto, label, at} 또는 None."""
    r = one(conn, "SELECT r.created_at, v.* FROM reinspect_results r JOIN rule_set_versions v ON v.id=r.rule_set_version_id "
                  "WHERE r.document_id=? AND r.changed=1 ORDER BY r.id DESC LIMIT 1", (document_id,))
    if not r:
        return None
    return {"title": change_title(conn, r), "auto": r["origin"] == "auto_apply", "label": r["label"], "at": (r["created_at"] or "")[:16]}
