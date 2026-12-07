"""app/schema.sql → supabase/migrations/<시각>_init.sql (Postgres DDL + RLS).

    python scripts/make_supabase_migration.py
    supabase db push

모든 테이블에 RLS를 켜고 정책은 두지 않는다: Supabase REST API(anon 키)로는 읽고 쓸 수 없고,
앱은 DB 소유자 계정으로 직접 접속하므로 영향이 없다.
"""
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from app.db import pg_schema_sql  # noqa: E402


def main(name="20261207000000_init.sql"):
    ddl = pg_schema_sql()
    tables = re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", ddl)
    rls = "\n".join(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;" for t in tables)
    out = BASE / "supabase" / "migrations" / name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("-- 자동 생성: scripts/make_supabase_migration.py (원본 app/schema.sql)\n\n" + ddl +
                   "\n-- REST API(anon/authenticated)로는 접근 불가\n" + rls + "\n", encoding="utf-8")
    print(out, len(tables), "tables")


if __name__ == "__main__":
    main()
