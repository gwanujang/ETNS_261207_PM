"""시연 데이터 스냅숏(deploy/demo_snapshot)을 Postgres(Supabase)로 옮긴다.

    $env:DATABASE_URL="postgresql://..."; python scripts/load_demo_to_supabase.py [--replace]

테이블이 비어 있어야 한다(--replace 면 먼저 비움). id 를 그대로 옮기고 일련번호를 맞춘다.
엑셀 파일(storage/)은 file_blobs 테이블에 넣는다.
"""
import re
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app.db import PgConnection, database_url, now_str, pg_schema_sql  # noqa: E402

SNAP = BASE / "deploy" / "demo_snapshot"


def main(replace=False):
    url = database_url()
    if not url:
        sys.exit("DATABASE_URL 을 설정하세요.")
    src = sqlite3.connect(SNAP / "data" / "app.db")
    src.row_factory = sqlite3.Row
    pg = PgConnection(url)
    tables = re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", pg_schema_sql())
    have = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if replace:
        pg.raw.execute("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE")
    elif pg.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        sys.exit("이미 데이터가 있습니다. 덮어쓰려면 --replace")
    total = 0
    for t in tables:
        if t not in have or t == "file_blobs":
            continue
        rs = src.execute(f"SELECT * FROM {t}").fetchall()
        if not rs:
            continue
        cols = rs[0].keys()
        for i in range(0, len(rs), 200):
            chunk = rs[i:i + 200]
            ph = ",".join("(" + ",".join("?" * len(cols)) + ")" for _ in chunk)
            pg.execute(f"INSERT INTO {t}({','.join(cols)}) VALUES {ph} RETURNING 1",
                       [v for r in chunk for v in tuple(r)])
        if "id" in cols:
            pg.raw.execute(f"SELECT setval(pg_get_serial_sequence('{t}','id'), (SELECT COALESCE(MAX(id),1) FROM {t}))")
        total += len(rs)
        print(f"  {t}: {len(rs)}")
    n = 0
    for p in sorted((SNAP / "storage").rglob("*")):
        if p.is_file():
            rel = p.relative_to(SNAP).as_posix()
            pg.execute("INSERT INTO file_blobs(path, data, updated_at) VALUES (?,?,?) RETURNING path", (rel, p.read_bytes(), now_str()))
            n += 1
    pg.commit()
    pg.close()
    print(f"완료: 행 {total}개, 파일 {n}개")


if __name__ == "__main__":
    main(replace="--replace" in sys.argv)
