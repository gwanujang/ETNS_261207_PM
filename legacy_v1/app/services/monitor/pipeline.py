"""모니터링 파이프라인: 수집 → 판정 → 요약/영향 룰 → (확정만) 반영 → 브리핑 생성."""
import hashlib
from datetime import date

from app.db import dumps, loads, now_str
from app.services import audit_service, rule_service, settings_service
from app.services.monitor import applier, classifier, summarizer
from app.services.monitor.collectors import get_collector

STAGE_ORDER = {s: i for i, s in enumerate(classifier.STAGES)}


def _source_dict(row):
    d = dict(row)
    d["parse_config"] = loads(d.get("parse_config"), {})
    return d


def _all_rules(conn):
    seen = {}
    for r in conn.execute("SELECT * FROM rules WHERE status='active' ORDER BY tax_year DESC, version DESC"):
        if r["rule_id"] not in seen:
            seen[r["rule_id"]] = rule_service.parse(r)
    return list(seen.values())


def ingest_item(conn, source: dict, raw: dict, settings: dict, today: date, actor: str = "system") -> int:
    """수집 항목 1건 저장/갱신 + 판정 + 영향 룰 + 반영. item id 반환."""
    title = (raw.get("title") or "").strip() or "(제목 없음)"
    content = raw.get("content") or ""
    h = hashlib.sha256(f"{raw.get('url') or ''}|{title}".encode("utf-8")).hexdigest()
    stage, reason, facts = classifier.classify(
        {"title": title, "content": content, **{k: raw.get(k) for k in ("promulgation_date", "effective_date", "tax_year")}},
        source, today)
    rules = _all_rules(conn)
    summ = summarizer.summarize(title, content, rules, settings["llm_enabled"])
    ts = now_str()
    proposed = raw.get("proposed_changes")
    existing = conn.execute("SELECT * FROM source_items WHERE content_hash=?", (h,)).fetchone()
    if existing:
        item_id = existing["id"]
        old_stage = existing["stage"]
        # 단계는 내려가지 않는다(이미 확인된 사실 유지)
        if STAGE_ORDER[stage] < STAGE_ORDER[old_stage]:
            stage, reason = old_stage, existing["stage_reason"]
        conn.execute(
            """UPDATE source_items SET content_text=?, stage=?, stage_reason=?, promulgation_date=COALESCE(?, promulgation_date),
               effective_date=COALESCE(?, effective_date), tax_year=COALESCE(?, tax_year), summary=?, summary_by=?,
               proposed_changes=COALESCE(?, proposed_changes), updated_at=? WHERE id=?""",
            (content, stage, reason, facts["promulgation_date"], facts["effective_date"], facts["tax_year"],
             summ["summary"], summ["summary_by"], dumps(proposed) if proposed else None, ts, item_id))
        if old_stage != stage:
            conn.execute("INSERT INTO item_stage_history(item_id, from_stage, to_stage, reason, changed_at) VALUES (?,?,?,?,?)",
                         (item_id, old_stage, stage, reason, ts))
            audit_service.log(conn, actor, "ITEM_STAGE_CHANGE", "source_item", item_id,
                              {"from": old_stage, "to": stage, "reason": reason}, commit=False)
    else:
        cur = conn.execute(
            """INSERT INTO source_items(source_id, title, url, content_text, content_hash, published_at, stage, stage_reason,
               promulgation_date, effective_date, tax_year, summary, summary_by, proposed_changes, apply_state, is_sample,
               first_seen_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (source["id"], title, raw.get("url"), content, h, raw.get("published_at"), stage, reason,
             facts["promulgation_date"], facts["effective_date"], facts["tax_year"], summ["summary"], summ["summary_by"],
             dumps(proposed) if proposed else None, "none", 1 if raw.get("_sample") else 0, ts, ts))
        item_id = cur.lastrowid
        conn.execute("INSERT INTO item_stage_history(item_id, from_stage, to_stage, reason, changed_at) VALUES (?,?,?,?,?)",
                     (item_id, None, stage, reason, ts))
        audit_service.log(conn, actor, "ITEM_DETECTED", "source_item", item_id,
                          {"title": title, "stage": stage, "source": source["name"]}, commit=False)
    impacts = list(summ["impacts"])
    for ch in proposed or []:
        if ch.get("rule_id"):
            impacts.append((ch["rule_id"], "high", "structured"))
    for rid, conf, by in impacts:
        conn.execute("INSERT OR IGNORE INTO item_impacts(item_id, rule_id, suggested_by, confidence, created_at) VALUES (?,?,?,?,?)",
                     (item_id, rid, by, conf, ts))
    conn.commit()
    if stage in applier.APPLICABLE_STAGES:
        applier.process_item(conn, item_id, settings["rule_apply_mode"], actor)
    return item_id


def advance_effective(conn, today: date):
    rows = conn.execute("SELECT id, effective_date FROM source_items WHERE stage='confirmed'").fetchall()
    for r in rows:
        if classifier.advance_effective("confirmed", r["effective_date"], today):
            conn.execute("UPDATE source_items SET stage='effective', stage_reason='시행일 도래', updated_at=? WHERE id=?",
                         (now_str(), r["id"]))
            conn.execute("INSERT INTO item_stage_history(item_id, from_stage, to_stage, reason, changed_at) VALUES (?,?,?,?,?)",
                         (r["id"], "confirmed", "effective", "시행일 도래", now_str()))
            audit_service.log(conn, "system", "ITEM_STAGE_CHANGE", "source_item", r["id"],
                              {"from": "confirmed", "to": "effective"}, commit=False)
    conn.commit()


def run_monitor(conn, today: date = None, actor: str = "system") -> dict:
    today = today or date.today()
    settings = settings_service.typed(conn)
    stats = {"sources": 0, "items": 0, "errors": []}
    for row in conn.execute("SELECT * FROM sources WHERE enabled=1 ORDER BY id").fetchall():
        src = _source_dict(row)
        stats["sources"] += 1
        try:
            raws = get_collector(src, settings["sample_mode"]).fetch(src)
            for raw in raws:
                ingest_item(conn, src, raw, settings, today, actor)
                stats["items"] += 1
            conn.execute("UPDATE sources SET last_checked_at=?, last_status='ok', last_error=NULL WHERE id=?",
                         (now_str(), src["id"]))
        except Exception as e:  # 출처 하나의 실패가 전체를 멈추지 않는다
            conn.rollback()
            msg = f"{type(e).__name__}: {e}"[:300]
            stats["errors"].append({"source": src["name"], "error": msg})
            conn.execute("UPDATE sources SET last_checked_at=?, last_status='error', last_error=? WHERE id=?",
                         (now_str(), msg, src["id"]))
        conn.commit()
    advance_effective(conn, today)
    b = build_briefing(conn, today, "ok" if not stats["errors"] else "partial")
    audit_service.log(conn, actor, "SOURCE_COLLECT", "briefing", today.isoformat(),
                      {"sources": stats["sources"], "items": stats["items"], "errors": stats["errors"],
                       "sample_mode": settings["sample_mode"]},
                      result="ok" if not stats["errors"] else "partial")
    stats["briefing"] = b
    return stats


def build_briefing(conn, today: date, run_status: str = "ok") -> dict:
    """오늘 갱신된 항목을 단계별로 묶어 브리핑 생성(날짜별 1건, 재실행 시 갱신)."""
    day = today.isoformat()
    rows = conn.execute(
        """SELECT i.*, s.name AS source_name, s.category, s.trust_grade FROM source_items i
           JOIN sources s ON s.id=i.source_id WHERE substr(i.updated_at,1,10)=? OR substr(i.first_seen_at,1,10)=?
           ORDER BY i.id""", (day, day)).fetchall()
    groups = {"confirmed": [], "resolved": [], "candidate": [], "detected": []}
    for r in rows:
        impacts = [dict(x) for x in conn.execute(
            "SELECT rule_id, suggested_by, confidence, resulting_rule_version FROM item_impacts WHERE item_id=? ORDER BY rule_id",
            (r["id"],))]
        entry = {"id": r["id"], "title": r["title"], "url": r["url"], "source": r["source_name"],
                 "grade": r["trust_grade"], "stage": r["stage"], "stage_reason": r["stage_reason"],
                 "summary": r["summary"], "apply_state": r["apply_state"], "impacts": impacts,
                 "promulgation_date": r["promulgation_date"], "effective_date": r["effective_date"], "tax_year": r["tax_year"]}
        key = "confirmed" if r["stage"] in ("confirmed", "effective") else r["stage"]
        groups[key].append(entry)
    payload = {"groups": groups}
    counts = (len(groups["confirmed"]), len(groups["candidate"]) + len(groups["resolved"]), len(groups["detected"]))
    conn.execute(
        """INSERT INTO briefings(briefing_date, confirmed_count, candidate_count, detected_count, payload, run_status, generated_at)
           VALUES (?,?,?,?,?,?,?) ON CONFLICT(briefing_date) DO UPDATE SET confirmed_count=excluded.confirmed_count,
           candidate_count=excluded.candidate_count, detected_count=excluded.detected_count, payload=excluded.payload,
           run_status=excluded.run_status, generated_at=excluded.generated_at""",
        (day, *counts, dumps(payload), run_status, now_str()))
    conn.commit()
    return {"date": day, "confirmed": counts[0], "candidate": counts[1], "detected": counts[2], "groups": groups}


def get_briefing(conn, day: str):
    r = conn.execute("SELECT * FROM briefings WHERE briefing_date=?", (day,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["payload"] = loads(d["payload"], {"groups": {}})
    # 반영 상태는 최신값으로 갱신해 보여준다
    for items in d["payload"].get("groups", {}).values():
        for it in items:
            cur = conn.execute("SELECT apply_state, stage FROM source_items WHERE id=?", (it["id"],)).fetchone()
            if cur:
                it["apply_state"], it["stage"] = cur["apply_state"], cur["stage"]
    return d
