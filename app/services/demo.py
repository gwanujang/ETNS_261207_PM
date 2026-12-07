"""시연 도우미(샘플 모드 전용): 시연용 가상 개정(자녀세액공제 상향, SAMPLE-2215000)을 리허설 전 상태로 되돌린다.

지우지 않고 기록을 남기는 방식:
  1. 이 개정으로 반영된 기준 버전이 지금 활성이면 직전 버전으로 정식 롤백(새 버전·회귀 테스트·재검수)
  2. 반영 전 변경안은 반려
  3. 리허설한 개정 항목·원천 이벤트는 키 뒤에 '-리허설N'을 붙이고 '종료'로 돌려 기록만 남긴다
→ 다음에 [수집]을 누르면 같은 가상 개정이 처음처럼 다시 잡힌다.
"""
from app.db import now_str, one, rows
from app.services import audit
from app.services.ruleset import apply, proposals, versions

ITEM_KEY = "SAMPLE-2215000"
SOURCE_KEYS = ("SAMPLE-2215000", "SAMPLE-LAW-22015")


def amendment_state(conn):
    """→ 'ready'(수집 전) | 'collected'(수집됨, 반영 전) | 'applied'(기준 반영됨)"""
    item = one(conn, "SELECT id FROM amendment_items WHERE item_key=?", (ITEM_KEY,))
    if item is None:
        return "ready"
    for p in rows(conn, "SELECT * FROM rule_change_proposals WHERE item_id=?", (item["id"],)):
        active = versions.active_version(conn, p["tax_year"])
        if p["result_version_id"] and active and active["id"] == p["result_version_id"]:
            return "applied"
    return "collected"


def reset_amendment(conn, actor):
    """→ 한 일 목록(문장). 이미 처음 상태면 빈 목록."""
    item = one(conn, "SELECT * FROM amendment_items WHERE item_key=?", (ITEM_KEY,))
    if item is None:
        return []
    done = []
    for p in rows(conn, "SELECT * FROM rule_change_proposals WHERE item_id=? ORDER BY id", (item["id"],)):
        active = versions.active_version(conn, p["tax_year"])
        if p["result_version_id"] and active and active["id"] == p["result_version_id"]:
            res = apply.rollback(conn, p["base_version_id"], actor)
            if res["status"] != "applied":
                raise RuntimeError("롤백이 회귀 테스트에서 막혔습니다(기준 형식 오류).")
            done.append(f"기준을 {versions.get_version(conn, res['version_id'])['label']}(직전 값)로 되돌림")
            if p["status"] != "applied":
                conn.execute("UPDATE rule_change_proposals SET status='applied' WHERE id=?", (p["id"],))
        elif p["status"] in ("draft", "blocked", "testing"):
            conn.execute("UPDATE rule_change_proposals SET status='draft' WHERE id=?", (p["id"],))
            proposals.reject(conn, p["id"], actor, "시연 리허설 초기화")
            done.append(f"변경안 #{p['id']} 반려")
    n = conn.execute("SELECT COUNT(*) FROM amendment_items WHERE item_key LIKE ?", (ITEM_KEY + "-리허설%",)).fetchone()[0] + 1
    suffix = f"-리허설{n}"
    for k in SOURCE_KEYS:
        conn.execute("UPDATE law_raw_events SET source_key=? WHERE source_key=?", (k + suffix, k))
    conn.execute("UPDATE amendment_items SET item_key=?, bill_no=?, stage='closed', closed_reason=?, updated_at=? WHERE id=?",
                 (ITEM_KEY + suffix, ITEM_KEY + suffix, "시연 리허설 기록(초기화)", now_str(), item["id"]))
    audit.log(conn, actor, "DEMO_AMENDMENT_RESET", "amendment_item", item["id"], {"renamed_to": ITEM_KEY + suffix, "done": done})
    done.append(f"리허설 기록은 {ITEM_KEY + suffix}(종료)로 보관")
    return done
