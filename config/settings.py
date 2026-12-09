"""경로·기본 설정.

저장 경로에 공백과 괄호가 있으므로 모든 경로는 pathlib로 다루고,
DB에는 프로젝트 폴더(BASE_DIR) 기준 상대 경로만 저장한다.
세법 수치는 여기에 두지 않는다(기준 DB의 rule_params에서만 조회).
"""
import json
import os
from functools import lru_cache
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
SCHEMA_DIR = CONFIG_DIR / "schemas"
DATA_DIR = BASE_DIR / "data"
SEED_DIR = DATA_DIR / "seed"
SAMPLE_LAW_DIR = DATA_DIR / "sample_law_events"
REGRESSION_DOCS_DIR = DATA_DIR / "regression_docs"
# 쓰기 위치: 로컬은 프로젝트 폴더, Vercel 같은 읽기 전용 환경은 APP_DATA_ROOT(예: /tmp/payroll)
WRITE_ROOT = Path(os.environ["APP_DATA_ROOT"]).resolve() if os.environ.get("APP_DATA_ROOT") else BASE_DIR
RUNTIME_DATA_DIR = WRITE_ROOT / "data"     # DB·키 파일(시드 JSON은 DATA_DIR에서 읽음)
DB_PATH = RUNTIME_DATA_DIR / "app.db"
STORAGE_DIR = WRITE_ROOT / "storage"
SAMPLE_XLSX_DIR = BASE_DIR / "samples"

MAX_UPLOAD_BYTES = 10 * 1024 * 1024

DISCLAIMER = "본 서비스는 검수 보조 도구이며 최종 판단과 책임은 담당자에게 있습니다."

# 설정 화면에서 바꾸는 운영 정책 기본값(세법 수치 아님)
DEFAULT_SETTINGS = {
    "tracked_laws": ["소득세법", "소득세법 시행령", "소득세법 시행규칙", "조세특례제한법", "조세특례제한법 시행령"],
    "notify_stages": ["detected", "candidate", "passed", "confirmed", "effective", "closed"],
    "auto_apply_enabled": True,
    "approval_required": False,   # 내부 결재: 켜면 예외 처리·마감 해제·기준 확인을 운영 권한자만 결정
    "fix_mode": "confirm",
    "auto_fix_rules": ["YE-08", "YE-09", "YE-10", "YE-11", "YE-12", "YE-13"],
    "auto_fix_amount_threshold": 100000,
    "auto_fix_min_confidence": 0.90,
    "recent_rule_protect_days": 30,
    "reinspect_window_days": 90,
    "llm_enabled": False,
    "llm_model": "claude-opus-5-5",
    "sample_mode": True,
    "sample_clock": "",
    "esrm_adapter": "mock",
    "presentation_mode": False,
    "rule_owners": {},   # 룰별 기본 처리 주체 변경(관리자 설정). 비어 있으면 config/rule_owners.json
}

STAGES = ["detected", "candidate", "passed", "confirmed", "effective"]
STAGE_LABEL = {"detected": "감지", "candidate": "후보", "passed": "의결", "confirmed": "확정",
               "effective": "시행", "closed": "종결"}


def to_rel(path, base: Path = WRITE_ROOT) -> str:
    """절대 경로 → 프로젝트 기준 상대 경로(posix). 프로젝트 밖이면 ValueError."""
    return Path(path).resolve().relative_to(base.resolve()).as_posix()


def from_rel(rel: str, base: Path = WRITE_ROOT) -> Path:
    """상대 경로 → 절대 경로. 프로젝트 밖으로 나가면 ValueError."""
    p = (base / rel).resolve()
    p.relative_to(base.resolve())
    return p


@lru_cache(maxsize=None)
def load_config(name: str):
    """config/<name>.json 로드(캐시)."""
    return json.loads((CONFIG_DIR / f"{name}.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def load_schema(name: str):
    return json.loads((SCHEMA_DIR / f"{name}.json").read_text(encoding="utf-8"))
