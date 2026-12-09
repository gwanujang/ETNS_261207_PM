"""급한 순서 시연용 추가 샘플(가상)을 지금 DB에 넣는다(내용은 app/services/demo_samples.py).

기본은 미리 보기, --apply 를 붙여야 실제로 넣는다. 운영에는 관리 > 시연 샘플 화면에서 넣는다
(운영 DB 주소·개인정보 해시 키는 운영 환경에만 있으므로).
"""
import argparse
import os
import sys
import tempfile
from pathlib import Path

if not os.environ.get("APP_DATA_ROOT") and os.environ.get("DATABASE_URL"):   # 운영 DB를 쓸 때 로컬 저장 파일이 가리지 않게
    os.environ["APP_DATA_ROOT"] = tempfile.mkdtemp(prefix="load_samples_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as dbm  # noqa: E402
from app.db import connect, one  # noqa: E402
from app.services import demo_samples  # noqa: E402
from config.settings import DB_PATH  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = connect(DB_PATH)
    try:
        print("대상:", "Postgres" if dbm.is_pg() else f"로컬 {DB_PATH}")
        clock = one(conn, "SELECT value FROM settings WHERE key='sample_clock'")
        print("기준일(바꾸지 않음):", clock["value"] if clock else "-")
        steps = demo_samples.plan(conn)
        for s in demo_samples.describe(steps):
            print(" -", s)
        if not steps:
            print("넣을 것이 없습니다(이미 모두 있음).")
        elif args.apply:
            for line in demo_samples.apply(conn, steps):
                print(line)
            print("완료")
        else:
            print("미리 보기(바꾸지 않음). 넣으려면 --apply")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
