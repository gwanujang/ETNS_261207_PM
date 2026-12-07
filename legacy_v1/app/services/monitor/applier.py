"""확정 항목만 기준 DB에 반영.

- 후보·의결·감지 단계는 반영하지 않는다(영향 예상 룰만 표시).
- 반영은 항목에 구조화된 변경값(proposed_changes)이 있을 때만. 본문에서 수치를 추정해 넣지 않는다.
- rule_apply_mode: auto_notify(자동 반영 후 알림) / admin_approval(관리자 승인제)
"""
import copy

from app.db import dumps, loads, now_str
from app.services import audit_service, rule_service

APPLICABLE_STAGES = ("confirmed", "effective")


def _build_fields(conn, change: dict, item: dict):
    rid = change.get("rule_id")
    base = rule_service.get_current(conn, rid, change.get("tax_year")) or rule_service.get_current(conn, rid) \
        or rule_service.get_latest(conn, rid)
    if not base:
        raise ValueError(f"룰 {rid}이(가) 기준 DB에 없습니다.")
    formula = copy.deepcopy(base["formula"])
    if "formula" in change:
        formula = change["formula"]
    formula.update(change.get("formula_patch") or {})
    fields = {
        "formula": formula,
        "tax_year": int(change.get("tax_year") or item.get("tax_year") or base["tax_year"]),
        "effective_date": item.get("effective_date") or base.get("effective_date"),
        "source_ref": f"{item['title']} (공포 {item.get('promulgation_date') or '-'})",
        "source_url": item.get("url") or base.get("source_url"),
        # 샘플 데이터에서 온 값은 샘플값 유지, 실제 공식 출처 값은 '검증 대기'(verified_at 없음)로 들어간다
        "is_sample": 1 if item.get("is_sample") else 0,
    }
    if "item_name" in change:
        fields["item_name"] = change["item_name"]
    return rid, fields


def process_item(conn, item_id: int, mode: str, actor: str = "system") -> str:
    """확정 항목 1건 처리. 결과 apply_state 반환."""
    item = dict(conn.execute("SELECT * FROM source_items WHERE id=?", (item_id,)).fetchone())
    if item["stage"] not in APPLICABLE_STAGES or item["apply_state"] in ("applied", "rejected", "pending_approval"):
        return item["apply_state"]
    changes = loads(item.get("proposed_changes"), []) or []
    if not changes:
        state = "pending_value"
        conn.execute("UPDATE source_items SET apply_state=?, updated_at=? WHERE id=?", (state, now_str(), item_id))
        audit_service.log(conn, actor, "RULE_APPLY_WAIT_VALUE", "source_item", item_id,
                          {"reason": "구조화된 변경값 없음 - 값 입력 필요"}, commit=False)
        conn.commit()
        return state
    status = "active" if mode == "auto_notify" else "pending_approval"
    for ch in changes:
        rid, fields = _build_fields(conn, ch, item)
        new = rule_service.create_version(
            conn, rid, fields, actor, origin="monitor", origin_ref=item_id,
            change_note=f"모니터링 확정 항목 #{item_id} 반영", status=status,
            approver=("system(자동 반영)" if status == "active" else None), commit=False)
        conn.execute("UPDATE item_impacts SET resulting_rule_version=? WHERE item_id=? AND rule_id=?",
                     (new["version"], item_id, rid))
        if not conn.execute("SELECT 1 FROM item_impacts WHERE item_id=? AND rule_id=?", (item_id, rid)).fetchone():
            conn.execute("INSERT INTO item_impacts(item_id, rule_id, suggested_by, confidence, resulting_rule_version, created_at) "
                         "VALUES (?,?,?,?,?,?)", (item_id, rid, "structured", "high", new["version"], now_str()))
    state = "applied" if status == "active" else "pending_approval"
    conn.execute("UPDATE source_items SET apply_state=?, updated_at=? WHERE id=?", (state, now_str(), item_id))
    conn.commit()
    return state


def approve_item(conn, item_id: int, actor: str):
    """관리자 승인제: 항목에 연결된 pending 룰 버전을 활성화."""
    rows = conn.execute("SELECT id FROM rules WHERE origin='monitor' AND origin_ref=? AND status='pending_approval'",
                        (item_id,)).fetchall()
    for r in rows:
        rule_service.approve_pending(conn, r["id"], actor)
    conn.execute("UPDATE source_items SET apply_state='applied', updated_at=? WHERE id=?", (now_str(), item_id))
    conn.commit()
    return len(rows)


def reject_item(conn, item_id: int, actor: str):
    rows = conn.execute("SELECT id FROM rules WHERE origin='monitor' AND origin_ref=? AND status='pending_approval'",
                        (item_id,)).fetchall()
    for r in rows:
        rule_service.reject_pending(conn, r["id"], actor)
    conn.execute("UPDATE source_items SET apply_state='rejected', updated_at=? WHERE id=?", (now_str(), item_id))
    audit_service.log(conn, actor, "ITEM_REJECT", "source_item", item_id, None, commit=False)
    conn.commit()


def set_values(conn, item_id: int, changes: list, actor: str, mode: str) -> str:
    """'값 입력 필요' 항목에 관리자가 구조화 변경값을 입력."""
    for ch in changes:
        if not isinstance(ch, dict) or not ch.get("rule_id") or not ("formula_patch" in ch or "formula" in ch):
            raise ValueError('각 항목은 {"rule_id": "R-008", "formula_patch": {...}} 형식이어야 합니다.')
    conn.execute("UPDATE source_items SET proposed_changes=?, apply_state='none', updated_at=? WHERE id=?",
                 (dumps(changes), now_str(), item_id))
    audit_service.log(conn, actor, "ITEM_SET_VALUES", "source_item", item_id, {"changes": changes}, commit=False)
    conn.commit()
    return process_item(conn, item_id, mode, actor)
