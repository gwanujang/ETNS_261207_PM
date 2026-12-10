"""개정 항목 추적: 수집 → 항목 병합 → 5단계 판정(원천 필드 규칙) → 단계 변경 시에만 알림 → 확정 시 변경안 생성."""
import hashlib
import time
from datetime import date

from app.adapters.law import ADAPTERS, LawSourceError
from app.db import dumps, loads, now_str, one, rows
from app.services import audit, notify, settings_service
from config.settings import STAGE_LABEL, STAGES, load_config

ITEM_FIELDS = ["law_name", "title", "summary", "bill_no", "promulgation_no", "proposed_date", "pre_announce_date",
               "pre_announce_end_date", "committee_passed_date", "plenary_passed_date", "cabinet_passed_date",
               "promulgation_date", "effective_date", "tax_year_suggested"]


def _hash(obj):
    return hashlib.sha256(dumps(obj).encode("utf-8")).hexdigest()


def classify(item: dict, today: date):
    """→ (stage, {stage: 날짜}, hold_reason)."""
    cfg = load_config("stage_rules")
    closed = cfg["closed"]
    if item.get(closed["field"]) in closed["values"] or item.get("closed_reason"):
        return "closed", {}, None
    dates = {}
    stage = None
    for rule in cfg["rules"]:
        ok = all(item.get(f) for f in rule.get("all_present", [])) if "all_present" in rule \
            else any(item.get(f) for f in rule.get("any_present", []))
        if ok:
            d = next((item.get(f) for f in rule["date_fields"] if item.get(f)), None)
            dates[rule["stage"]] = d
            stage = stage or rule["stage"]
    if stage == "confirmed" and item.get("tax_year_confirmed_at"):
        dates["confirmed"] = max(dates.get("confirmed") or "", item["tax_year_confirmed_at"][:10])
    if stage == "confirmed" and item.get("effective_date") and item["effective_date"] <= today.isoformat():
        stage = "effective"
        dates["effective"] = item["effective_date"]
    hold = None
    if stage in ("passed", "candidate", "detected") and item.get("promulgation_date"):
        missing = [cfg["hold_reasons"][f] for f in ("promulgation_date", "effective_date", "tax_year") if not item.get(f)]
        hold = "확정 보류: " + ", ".join(missing) if missing else None
    return stage or "detected", dates, hold


def _item_key(e):
    f = e["fields"]
    return f.get("bill_no") or e["source_key"]


def _merge(conn, e):
    """원천 이벤트를 항목에 병합. → (item_id, created)"""
    key = _item_key(e)
    f = e["fields"]
    it = one(conn, "SELECT * FROM amendment_items WHERE item_key=?", (key,))
    ts = now_str()
    created = False
    if it is None:
        conn.execute("INSERT INTO amendment_items(item_key, stage, is_sample, created_at, updated_at) VALUES (?,?,?,?,?)",
                     (key, "new", 1 if e["source"] == "sample" or key.startswith("SAMPLE") else 0, ts, ts))
        it = one(conn, "SELECT * FROM amendment_items WHERE item_key=?", (key,))
        created = True
    sets, args = [], []
    for k in ITEM_FIELDS:
        if f.get(k) not in (None, ""):
            sets.append(f"{k}=?")
            args.append(f[k])
    if f.get("status") in load_config("stage_rules")["closed"]["values"]:
        sets.append("closed_reason=?")
        args.append(f"{f['status']} ({f.get('status_date') or e['observed_on']})")
    if f.get("tax_year") and f.get("tax_year_preconfirmed"):
        sets += ["tax_year=?", "tax_year_confirmed_by=?", "tax_year_confirmed_at=?"]
        args += [int(f["tax_year"]), f.get("tax_year_basis") or "원천 자료(샘플 이력)", f.get("promulgation_date", e["observed_on"]) + " 00:00:00"]
    if f.get("articles"):
        arts = sorted(set(loads(it["articles"], []) + f["articles"]))
        sets.append("articles=?")
        args.append(dumps(arts))
    if f.get("old_new"):
        sets.append("old_new=?")
        args.append(dumps(f["old_new"]))
    if f.get("structured_changes"):
        sets.append("structured_changes=?")
        args.append(dumps(f["structured_changes"]))
    if f.get("history_only"):
        # 이력용 항목은 기존 요약을 유지(SQLite는 같은 칸 중복 대입 시 마지막 것만 적용 → Postgres용으로 명시)
        if "summary=?" in sets:
            i = sets.index("summary=?")
            del sets[i], args[i]
        sets.append("summary=COALESCE(summary,'')")
    if sets:
        conn.execute(f"UPDATE amendment_items SET {', '.join(sets)}, updated_at=? WHERE id=?", (*args, ts, it["id"]))
    if f.get("history_only"):
        conn.execute("UPDATE amendment_items SET structured_changes=COALESCE(structured_changes, ?) WHERE id=?",
                     (dumps({"history_only": True}), it["id"]))
    link_rules(conn, it["id"])
    return it["id"], created


def is_history_only(item):
    sc = loads(item.get("structured_changes"), None)
    return isinstance(sc, dict) and sc.get("history_only")


def link_rules(conn, item_id):
    it = one(conn, "SELECT articles FROM amendment_items WHERE id=?", (item_id,))
    amap = load_config("article_rule_map")["map"]
    for art in loads(it["articles"], []):
        for rid, pkey in amap.get(art, []):
            conn.execute("INSERT OR IGNORE INTO amendment_rule_links(item_id, rule_id, param_key, link_method) VALUES (?,?,?,?)",
                         (item_id, rid, pkey, "article_map"))


def _record_transitions(conn, item, old_stage, new_stage, dates, evidence, actor="system", reason=None):
    """old→new 사이의 단계를 날짜와 함께 이력에 남긴다(리플레이용). 앞으로만 이동."""
    ts = now_str()
    if new_stage == "closed":
        conn.execute("INSERT INTO amendment_stage_history(item_id, from_stage, to_stage, occurred_on, evidence, reason, changed_by, recorded_at) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (item["id"], old_stage if old_stage != "new" else None, "closed",
                      (evidence.get("status_date") or ts[:10]), dumps(evidence), reason or item.get("closed_reason"), actor, ts))
        return
    start = STAGES.index(old_stage) + 1 if old_stage in STAGES else 0
    prev = old_stage if old_stage in STAGES else None
    for s in STAGES[start:STAGES.index(new_stage) + 1]:
        d = dates.get(s)
        if s == "detected" and not d:
            d = next((dates[x] for x in STAGES if dates.get(x)), ts[:10])
        conn.execute("INSERT INTO amendment_stage_history(item_id, from_stage, to_stage, occurred_on, evidence, reason, changed_by, recorded_at) "
                     "VALUES (?,?,?,?,?,?,?,?)",
                     (item["id"], prev, s, d or ts[:10], dumps(evidence), reason, actor, ts))
        prev = s


def reclassify(conn, item_id, today, evidence=None, actor="system", reason=None):
    """판정 후 단계가 바뀌면 이력·알림·(확정 시)변경안. → (old, new) 또는 None"""
    from app.services.ruleset import proposals
    item = one(conn, "SELECT * FROM amendment_items WHERE id=?", (item_id,))
    old = item["stage"]
    new, dates, hold = classify(item, today)
    conn.execute("UPDATE amendment_items SET hold_reason=? WHERE id=?", (hold, item_id))
    if old == "closed":
        return None
    order = {s: i for i, s in enumerate(STAGES)}
    if new != "closed" and old in order and order[new] <= order[old]:
        return None
    conn.execute("UPDATE amendment_items SET stage=?, updated_at=? WHERE id=?", (new, now_str(), item_id))
    ev = {k: item.get(k) for k in ("bill_no", "promulgation_no", "proposed_date", "committee_passed_date", "plenary_passed_date",
                                    "cabinet_passed_date", "promulgation_date", "effective_date", "tax_year") if item.get(k)}
    ev.update(evidence or {})
    _record_transitions(conn, item, old, new, dates, ev, actor, reason)
    _notify_stage(conn, item, old, new, ev)
    if new in ("confirmed", "effective") and old not in ("confirmed", "effective") and not is_history_only(item):
        proposals.create_for_item(conn, item_id, actor)
    return old, new


def _notify_stage(conn, item, old, new, ev):
    s = settings_service.get_all(conn)
    if new not in (s.get("notify_stages") or []):
        return
    frm = "신규 감지" if old == "new" else STAGE_LABEL.get(old, old)
    basis = ", ".join(f"{k}={v}" for k, v in ev.items() if k in ("promulgation_date", "promulgation_no", "effective_date",
                                                                  "plenary_passed_date", "committee_passed_date", "tax_year"))
    links = rows(conn, "SELECT DISTINCT rule_id FROM amendment_rule_links WHERE item_id=? ORDER BY rule_id", (item["id"],))
    body = f"{frm} → {STAGE_LABEL.get(new, new)}" + (f" | 근거: {basis}" if basis else "") + \
           (f" | 영향 룰: {', '.join(l['rule_id'] for l in links)}" if links else "")
    notify.send(conn, "stage_change", f"[{STAGE_LABEL.get(new, new)}] {item['title'] or item['item_key']}", body,
                link=f"/amendments/{item['id']}", item_id=item["id"], to_stage=new)


def collect(conn, actor="system", retries=1):
    s = settings_service.get_all(conn)
    today = settings_service.today(conn)
    codes = ["sample"] if s.get("sample_mode") else ["moleg", "assembly"]
    summary = {"new_events": 0, "transitions": [], "errors": {}}
    touched = set()
    for code in codes:
        src = one(conn, "SELECT * FROM law_sources WHERE code=?", (code,))
        if not src or not src["enabled"]:
            continue
        events, err = None, None
        for attempt in range(max(1, retries)):      # 자동 확인은 출처별로 최대 3회 다시 시도
            try:
                events = ADAPTERS[code]().fetch_changes(today, s.get("tracked_laws") or [])
                break
            except LawSourceError as e:
                err = f"{e} (시도 {attempt + 1}/{max(1, retries)})"
                if attempt + 1 < retries:
                    time.sleep(min(2 ** attempt, 5))
        if events is None:
            conn.execute("UPDATE law_sources SET last_error=?, last_error_at=? WHERE id=?", (err, now_str(), src["id"]))
            summary["errors"][code] = err
            continue
        for e in sorted(events, key=lambda x: (x["observed_on"], x["source_key"])):
            h = _hash(e)
            cur = conn.execute("INSERT OR IGNORE INTO law_raw_events(source_id, source_key, payload, content_hash, fetched_at) VALUES (?,?,?,?,?)",
                               (src["id"], e["source_key"], dumps(e), h, now_str()))
            if not cur.rowcount:
                continue
            summary["new_events"] += 1
            item_id, _ = _merge(conn, e)
            conn.execute("UPDATE law_raw_events SET item_id=? WHERE id=?", (item_id, cur.lastrowid))
            ev = {"raw_event_id": cur.lastrowid, "source": e["source"], "observed_on": e["observed_on"]}
            if e["fields"].get("status_date"):
                ev["status_date"] = e["fields"]["status_date"]
            r = reclassify(conn, item_id, today, ev, actor)
            if r:
                summary["transitions"].append((item_id, *r))
            touched.add(item_id)
        conn.execute("UPDATE law_sources SET last_success_at=?, last_error=NULL WHERE id=?", (now_str(), src["id"]))
    # 시행일 도래 확인(새 이벤트가 없어도)
    for it in rows(conn, "SELECT id FROM amendment_items WHERE stage='confirmed'"):
        r = reclassify(conn, it["id"], today, {"check": "effective_date"}, actor)
        if r:
            summary["transitions"].append((it["id"], *r))
    audit.log(conn, actor, "SOURCE_COLLECT", "law_sources", ",".join(codes),
              {"new_events": summary["new_events"], "transitions": len(summary["transitions"]), "errors": summary["errors"]})
    return summary


def confirm_tax_year(conn, item_id, tax_year, actor):
    """관리자가 부칙 적용례를 확인해 적용 귀속연도 입력 → 재판정."""
    conn.execute("UPDATE amendment_items SET tax_year=?, tax_year_confirmed_by=?, tax_year_confirmed_at=?, updated_at=? WHERE id=?",
                 (int(tax_year), actor, now_str(), now_str(), item_id))
    audit.log(conn, actor, "AMENDMENT_TAX_YEAR_CONFIRM", "amendment_item", item_id, {"tax_year": int(tax_year)})
    return reclassify(conn, item_id, settings_service.today(conn), {"tax_year_confirmed_by": actor}, actor,
                      reason="관리자 적용 귀속연도 확인")


def add_link(conn, item_id, rule_id, param_key, actor):
    conn.execute("INSERT OR IGNORE INTO amendment_rule_links(item_id, rule_id, param_key, link_method) VALUES (?,?,?,?)",
                 (item_id, rule_id, param_key, "manual"))
    audit.log(conn, actor, "AMENDMENT_LINK_ADD", "amendment_item", item_id, {"rule_id": rule_id, "param_key": param_key})


def board(conn, law=None, tax_year=None, rule_id=None):
    sql = "SELECT * FROM amendment_items WHERE stage<>'new'"
    args = []
    if law:
        sql += " AND law_name=?"
        args.append(law)
    if tax_year:
        sql += " AND (tax_year=? OR tax_year_suggested=?)"
        args += [int(tax_year), int(tax_year)]
    if rule_id:
        sql += " AND id IN (SELECT item_id FROM amendment_rule_links WHERE rule_id=?)"
        args.append(rule_id)
    items = rows(conn, sql + " ORDER BY updated_at DESC", args)
    for it in items:
        it["links"] = rows(conn, "SELECT rule_id, param_key FROM amendment_rule_links WHERE item_id=? ORDER BY rule_id", (it["id"],))
        last = one(conn, "SELECT occurred_on FROM amendment_stage_history WHERE item_id=? ORDER BY id DESC LIMIT 1", (it["id"],))
        it["last_change"] = last["occurred_on"] if last else None
    cols = {s: [] for s in STAGES + ["closed"]}
    for it in items:
        cols.setdefault(it["stage"], []).append(it)
    return cols
