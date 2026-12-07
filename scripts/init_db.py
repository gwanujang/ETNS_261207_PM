"""DB 초기화: 샘플 엑셀(없으면 생성) → 스키마·시드·회귀 기준선.

사용:  python scripts/init_db.py          (기존 DB 유지, 빠진 시드만 채움)
       python scripts/init_db.py --reset  (data/app.db 와 storage/ 를 지우고 새로 만듦)
"""
import shutil
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from config.settings import DB_PATH, REGRESSION_DOCS_DIR, SAMPLE_XLSX_DIR, STORAGE_DIR  # noqa: E402


def main(reset=False):
    if reset:
        for p in (Path(DB_PATH), Path(str(DB_PATH) + "-wal"), Path(str(DB_PATH) + "-shm")):
            if p.exists():
                p.unlink()
        if Path(STORAGE_DIR).exists():
            shutil.rmtree(STORAGE_DIR)
        print("기존 DB·저장소를 지웠습니다.")
    if not list(Path(SAMPLE_XLSX_DIR).glob("*.xlsx")) or not list(Path(REGRESSION_DOCS_DIR).glob("regression_*.xlsx")):
        from scripts.make_sample_xlsx import build_all
        build_all()
        print("샘플 엑셀을 만들었습니다:", SAMPLE_XLSX_DIR)
    from app.seed import init_database
    init_database(DB_PATH)
    print("DB 준비 완료:", DB_PATH)


if __name__ == "__main__":
    main(reset="--reset" in sys.argv)
