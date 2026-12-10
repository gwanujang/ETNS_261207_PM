"""시연 도우미(샘플 모드 전용): 시연용 가상 개정 두 건을 리허설 전 상태로 되돌린다.

  · SAMPLE-2216500 장애인 추가공제 상향: 부칙에 적용 귀속연도가 명시된 확정 개정 → 수집되면 자동 반영되는 예
  · SAMPLE-2215000 자녀세액공제 상향: 적용 귀속연도 확인이 필요한 개정 → 담당자가 확인·회귀 테스트·승인하는 예

지우지 않고 기록을 남기는 방식:
  1. 시연 개정으로 바뀐 기준 값이 지금 활성 기준에 남아 있으면, 반영 전 값으로 되돌린 새 기준 버전을 만든다(회귀 테스트·재검수 포함)
  2. 반영 전 변경안은 반려
  3. 리허설한 개정 항목·원천 이벤트는 키 뒤에 '-리허설N'을 붙이고 '종료'로 돌려 기록만 남긴다
→ 다음에 [지금 확인]을 누르면 같은 가상 개정이 처음처럼 다시 잡힌다.
"""
from app.db import now_str, one, rows
from app.services import audit
from app.services.ruleset import proposals, versions

ITEM_KEY = "SAMPLE-2215000"            # 확인이 필요한 개정(설정 화면 상태 표시 기준)
AUTO_ITEM_KEY = "SAMPLE-2216500"       # 자동 반영되는 개정
DEMO_ITEMS = {ITEM_KEY: ("SAMPLE-2215000", "SAMPLE-LAW-22015"),
              AUTO_ITEM_KEY: ("SAMPLE-2216500", "SAMPLE-LAW-22016")}
SOURCE_KEYS = DEMO_ITEMS[ITEM_KEY]


def amendment_state(conn):
    """→ 'ready'(수집 전) | 'collected'(수집됨, 반영 전) | 'applied'(기준 반영됨) — 확인이 필요한 시연 개정 기준."""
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
    items = [i for i in (one(conn, "SELECT * FROM amendment_items WHERE item_key=?", (k,)) for k in DEMO_ITEMS) if i]
    if not items:
        return []
    done, applied = [], []
    for item in items:
        for p in rows(conn, "SELECT * FROM rule_change_proposals WHERE item_id=? ORDER BY id", (item["id"],)):
            if p["status"] == "applied":
                applied.append(p)
            elif p["status"] in ("draft", "blocked", "testing"):
                conn.execute("UPDATE rule_change_proposals SET status='draft' WHERE id=?", (p["id"],))
                proposals.reject(conn, p["id"], actor, "시연 리허설 초기화")
                done.append(f"변경안 #{p['id']} 반려")
    for ty, vals in proposals.restore_values(applied).items():
        res = proposals.revert_values(conn, ty, vals, actor, "시연 초기화: 시연 개정 반영 전 값으로")
        if res:
            done.append(f"기준을 {versions.get_version(conn, res['version_id'])['label']}(시연 개정 반영 전 값)로 되돌림")
    renamed = []
    for item in items:
        key = item["item_key"]
        n = conn.execute("SELECT COUNT(*) FROM amendment_items WHERE item_key LIKE ?", (key + "-리허설%",)).fetchone()[0] + 1
        suffix = f"-리허설{n}"
        for k in DEMO_ITEMS[key]:
            conn.execute("UPDATE law_raw_events SET source_key=? WHERE source_key=?", (k + suffix, k))
        conn.execute("UPDATE amendment_items SET item_key=?, bill_no=?, stage='closed', closed_reason=?, updated_at=? WHERE id=?",
                     (key + suffix, key + suffix, "시연 리허설 기록(초기화)", now_str(), item["id"]))
        renamed.append(key + suffix)
        done.append(f"리허설 기록은 {key + suffix}(종료)로 보관")
    from app.services import notify
    notify.seen_all(conn)
    done.append("이전 세법 소식·자동 반영 알림은 본 것으로 처리(다음 [지금 확인]부터 새 소식으로 뜸)")
    audit.log(conn, actor, "DEMO_AMENDMENT_RESET", "amendment_item", ",".join(str(i["id"]) for i in items),
              {"renamed_to": renamed, "done": done})
    return done
