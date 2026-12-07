"""Vercel 진입점.

Vercel 함수는 /tmp 에만 쓸 수 있으므로 DB·업로드 파일을 /tmp/payroll 에 둔다.
처음 뜰 때(콜드 스타트) deploy/demo_snapshot 의 시연 데이터를 복사해 시작한다.
/tmp 는 서버가 다시 시작되면 지워지므로, 사이트에서 바꾼 내용은 오래 남지 않는다.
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
if not (_root / "data" / "app.db").exists() and _snap.exists():
    shutil.copytree(_snap, _root, dirs_exist_ok=True)

from app import create_app  # noqa: E402

app = create_app()
