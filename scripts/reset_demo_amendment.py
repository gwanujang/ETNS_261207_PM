"""시연용 가상 개정(자녀세액공제 상향, SAMPLE-2215000)을 리허설 전 상태로 되돌린다.

    python scripts/reset_demo_amendment.py            # 로컬 data/app.db
    (Supabase는 DATABASE_URL·APP_DATA_ROOT(빈 임시 폴더)·PII_HMAC_KEY 를 설정하고 실행)

지우지 않고 기록을 남기는 방식:
  1. 이 개정으로 반영된 기준 버전이 지금 활성이면, 직전 버전으로 롤백(새 버전·회귀 테스트·재검수, 정식 절차)
  2. 반영 전 변경안은 반려
  3. 리허설한 개정 항목과 원천 이벤트는 키 뒤에 '-리허설N'을 붙이고 '종료'로 돌려 기록만 남긴다
→ 다음에 [수집]을 누르면 같은 가상 개정이 처음처럼 다시 잡힌다.
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app.db import connect, now_str, one, rows  # noqa: E402
from app.services import audit  # noqa: E402
from app.services.ruleset import apply, proposals, versions  # noqa: E402
from config.settings import DB_PATH  # noqa: E402

ITEM_KEY = "SAMPLE-2215000"
SOURCE_KEYS = ("SAMPLE-2215000", "SAMPLE-LAW-22015")
ACTOR = "관리자"


def main():
    conn = connect(DB_PATH)
    try:
        reset(conn)
        conn.commit()
    finally:
        conn.close()


def reset(conn):
    item = one(conn, "SELECT * FROM amendment_items WHERE item_key=?", (ITEM_KEY,))
    if item is None:
        print("리허설 기록 없음: 이미 처음 상태입니다.")
        return False
    for p in rows(conn, "SELECT * FROM rule_change_proposals WHERE item_id=? ORDER BY id", (item["id"],)):
        active = versions.active_version(conn, p["tax_year"])
        if p["result_version_id"] and active and active["id"] == p["result_version_id"]:
            # 반영된 기준이 지금 활성이면(변경안 상태 표시와 무관하게) 직전 버전으로 정식 롤백
            keys = [c["case_key"] for c in regression_cases(conn, p["tax_year"])]
            res = apply.rollback(conn, p["base_version_id"], ACTOR, accepted=keys)
            print(f"기준 롤백: {res['status']} → {versions.get_version(conn, res['version_id'])['label']}")
            if res["status"] != "applied":
                raise RuntimeError("롤백이 회귀 테스트에서 막혔습니다.")
            if p["status"] != "applied":
                conn.execute("UPDATE rule_change_proposals SET status='applied' WHERE id=?", (p["id"],))
        elif p["status"] == "applied":
            print(f"주의: 변경안 #{p['id']}의 기준 버전이 이미 활성이 아니어서 롤백하지 않았습니다.")
        elif p["status"] in ("draft", "blocked", "testing"):
            conn.execute("UPDATE rule_change_proposals SET status='draft' WHERE id=?", (p["id"],))
            proposals.reject(conn, p["id"], ACTOR, "시연 리허설 초기화")
            print(f"변경안 #{p['id']} 반려")
    n = conn.execute("SELECT COUNT(*) FROM amendment_items WHERE item_key LIKE ?", (ITEM_KEY + "-리허설%",)).fetchone()[0] + 1
    suffix = f"-리허설{n}"
    for k in SOURCE_KEYS:
        conn.execute("UPDATE law_raw_events SET source_key=? WHERE source_key=?", (k + suffix, k))
    conn.execute("UPDATE amendment_items SET item_key=?, bill_no=?, stage='closed', closed_reason=?, updated_at=? WHERE id=?",
                 (ITEM_KEY + suffix, ITEM_KEY + suffix, "시연 리허설 기록(초기화)", now_str(), item["id"]))
    audit.log(conn, ACTOR, "DEMO_AMENDMENT_RESET", "amendment_item", item["id"], {"renamed_to": ITEM_KEY + suffix})
    print(f"초기화 완료: 리허설 기록은 {ITEM_KEY + suffix}(종료)로 남았습니다. [수집]을 누르면 다시 잡힙니다.")
    return True


def regression_cases(conn, tax_year):
    from app.services.ruleset import regression
    return regression.cases_for(conn, tax_year)


if __name__ == "__main__":
    main()
