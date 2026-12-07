"""리플레이 모드: 단계 전환 이력과 기준 버전 이력을 날짜순 이벤트로 재생하고, 특정 날짜 기준 상태(as-of)를 계산한다(읽기 전용)."""
from app.db import loads, rows
from app.services.ruleset import versions
from config.settings import STAGE_LABEL, STAGES


def events(conn, date_from, date_to):
    out = []
    for h in rows(conn, "SELECT h.*, i.title, i.law_name, i.item_key FROM amendment_stage_history h JOIN amendment_items i ON i.id=h.item_id "
                        "WHERE h.occurred_on BETWEEN ? AND ? ORDER BY h.occurred_on, h.id", (date_from, date_to)):
        out.append({"date": h["occurred_on"], "type": "stage", "item_id": h["item_id"], "title": h["title"] or h["item_key"],
                    "law_name": h["law_name"], "from": h["from_stage"], "to": h["to_stage"],
                    "text": f"{h['title'] or h['item_key']}: {STAGE_LABEL.get(h['from_stage'], '신규')} → {STAGE_LABEL.get(h['to_stage'])}",
                    "order": h["id"]})
    for v in rows(conn, "SELECT * FROM rule_set_versions WHERE activated_at IS NOT NULL AND substr(activated_at,1,10) BETWEEN ? AND ? "
                        "ORDER BY activated_at", (date_from, date_to)):
        out.append({"date": v["activated_at"][:10], "type": "ruleset", "tax_year": v["tax_year"], "label": v["label"],
                    "origin": v["origin"], "text": f"기준 반영 {v['label']} ({v['origin']})", "order": 10**9 + v["id"]})
    out.sort(key=lambda e: (e["date"], e["order"]))
    return out


def board_as_of(conn, date):
    """각 항목의 해당 날짜 기준 단계(이력 중 occurred_on <= date의 마지막)."""
    cols = {s: [] for s in STAGES + ["closed"]}
    hist = rows(conn, "SELECT h.item_id, h.to_stage, h.occurred_on, i.title, i.item_key, i.law_name FROM amendment_stage_history h "
                      "JOIN amendment_items i ON i.id=h.item_id WHERE h.occurred_on<=? ORDER BY h.occurred_on, h.id", (date,))
    state = {}
    for h in hist:
        state[h["item_id"]] = h
    for h in state.values():
        cols.setdefault(h["to_stage"], []).append({"id": h["item_id"], "title": h["title"] or h["item_key"],
                                                   "law_name": h["law_name"], "since": h["occurred_on"]})
    return cols


def rulesets_as_of(conn, date):
    """귀속연도별로 해당 날짜에 활성이었던 기준 버전과 주요 파라미터."""
    out = []
    for ty in versions.tax_years(conn):
        v = rows(conn, "SELECT * FROM rule_set_versions WHERE tax_year=? AND activated_at IS NOT NULL AND substr(activated_at,1,10)<=? "
                       "AND status IN ('active','superseded') ORDER BY activated_at DESC, id DESC LIMIT 1", (ty, date))
        if not v:
            continue
        v = v[0]
        params = [{"rule_id": p["rule_id"], "param_key": p["param_key"], "value": loads(p["value"]),
                   "rule_version": p["rule_version"], "is_sample": p["is_sample"]}
                  for p in versions.param_rows(conn, v["id"])]
        out.append({"tax_year": ty, "label": v["label"], "activated_at": v["activated_at"], "params": params})
    return out


def as_of(conn, date):
    return {"date": date, "board": board_as_of(conn, date), "rulesets": rulesets_as_of(conn, date)}
