"""Vercel 배포용 시연 데이터 스냅숏(deploy/demo_snapshot) 만들기.

    python scripts/build_demo_snapshot.py

seed_demo.py 를 스냅숏 폴더에 대고 실행한다. 주민번호 해시 키는 deploy/.pii_hmac_key(깃에 올리지 않음)를 쓰며,
Vercel 환경 변수 PII_HMAC_KEY 에 같은 값을 넣어야 배포본에서 새로 올린 문서와 중복 판정이 맞는다.
"""
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
SNAP = BASE / "deploy" / "demo_snapshot"
KEY = BASE / "deploy" / ".pii_hmac_key"


def main():
    if not KEY.exists():
        KEY.write_text(secrets.token_hex(32), encoding="utf-8")
    if SNAP.exists():
        shutil.rmtree(SNAP)
    env = dict(os.environ, APP_DATA_ROOT=str(SNAP), PII_HMAC_KEY=KEY.read_text(encoding="utf-8").strip(),
               NO_SCHEDULER="1", PYTHONIOENCODING="utf-8")
    subprocess.run([sys.executable, str(BASE / "scripts" / "seed_demo.py")], env=env, check=True, cwd=BASE)
    db = SNAP / "data" / "app.db"
    c = sqlite3.connect(db)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.execute("PRAGMA journal_mode=DELETE")
    c.close()
    for p in (SNAP / "data").iterdir():   # 키 파일·WAL 조각은 스냅숏에 넣지 않음
        if p.name != "app.db":
            p.unlink()
    print("스냅숏 완료:", SNAP)


if __name__ == "__main__":
    main()
