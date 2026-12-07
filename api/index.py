"""Vercel 진입점.

Vercel 함수는 /tmp 에만 쓸 수 있으므로 DB·업로드 파일을 /tmp/payroll 에 둔다.
DATABASE_URL 이 있으면 Supabase(Postgres)에 저장해 데이터가 계속 남는다(엑셀 파일도 DB의 file_blobs에 보관).
없으면 처음 뜰 때 deploy/demo_snapshot 을 /tmp 로 복사해 시작하며, 서버가 다시 시작되면 처음 상태로 돌아간다.
"""
import os
import shutil
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
os.environ.setdefault("APP_DATA_ROOT", "/tmp/payroll")

_root = Path(os.environ["APP_DATA_ROOT"])
_snap = BASE / "deploy" / "demo_snapshot"
# DATABASE_URL(Supabase)이 있으면 DB·엑셀 파일은 Supabase에 있다 → 스냅숏 복사 안 함
if not os.environ.get("DATABASE_URL") and not (_root / "data" / "app.db").exists() and _snap.exists():
    shutil.copytree(_snap, _root, dirs_exist_ok=True)

from app import create_app  # noqa: E402

app = create_app()


def _apply_password_env():
    """배포본 비밀번호: 환경 변수 ADMIN_PASSWORD(·OPERATOR_PASSWORD)가 있으면 시작할 때마다 그 값으로 맞춘다.
    시연 데이터의 기본 비밀번호(admin/1234)가 공개 사이트에서 쓰이지 않게 하기 위함."""
    from werkzeug.security import generate_password_hash
    from app.db import connect
    conn = connect(app.config["DB_PATH"])
    try:
        for username, env in (("admin", "ADMIN_PASSWORD"), ("operator", "OPERATOR_PASSWORD")):
            pw = os.environ.get(env)
            if pw:
                conn.execute("UPDATE users SET password_hash=?, must_change_pw=0 WHERE username=?",
                             (generate_password_hash(pw), username))
        conn.commit()
    finally:
        conn.close()


_apply_password_env()
