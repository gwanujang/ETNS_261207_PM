"""시연용 가상 개정(자녀세액공제 상향)을 리허설 전 상태로 되돌린다. 화면에서는 관리 ▾ 설정 → '시연 초기화'.

    python scripts/reset_demo_amendment.py            # 로컬 data/app.db
    (Supabase는 DATABASE_URL·APP_DATA_ROOT(빈 임시 폴더)·PII_HMAC_KEY 를 설정하고 실행)
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app.db import connect  # noqa: E402
from app.services import demo  # noqa: E402
from config.settings import DB_PATH  # noqa: E402


def reset(conn, actor="관리자"):
    done = demo.reset_amendment(conn, actor)
    print("\n".join(done) if done else "리허설 기록 없음: 이미 처음 상태입니다.")
    return bool(done)


def main():
    conn = connect(DB_PATH)
    try:
        reset(conn)
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
