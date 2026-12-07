"""경로·기본 설정.

저장 경로에 공백과 괄호가 있으므로 모든 경로는 pathlib로 다루고,
DB에는 프로젝트 폴더(BASE_DIR) 기준 상대 경로만 저장한다.
"""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "config"
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "app.db"
UPLOAD_DIR = BASE_DIR / "uploads"
SAMPLE_SOURCES_DIR = DATA_DIR / "sample_sources"
SEED_RULES_PATH = DATA_DIR / "seed_rules.json"
SEED_SOURCES_PATH = DATA_DIR / "seed_sources.json"
XLSX_TEMPLATE_PATH = CONFIG_DIR / "xlsx_template.json"
SCHEMA_PATH = BASE_DIR / "app" / "schema.sql"

MAX_UPLOAD_BYTES = 5 * 1024 * 1024

DISCLAIMER = "본 서비스는 검수 보조 도구이며 최종 판단과 책임은 담당자에게 있습니다."

# 설정 화면에서 바꾸는 값의 기본값 (세법 수치 아님)
DEFAULT_SETTINGS = {
    "fix_mode": "confirm",              # confirm(확인 후 수정) / auto(자동 수정)
    "auto_scope": '["CALC"]',           # 자동 수정 적용 오류 유형(JSON 배열)
    "amount_threshold": "100000",       # 자동 수정 영향 금액 임계치(원)
    "recent_rule_days": "30",           # 최근 변경 룰 보호 기간(일)
    "briefing_time": "08:30",           # 아침 브리핑 시각
    "rule_apply_mode": "auto_notify",   # auto_notify(자동 반영 후 알림) / admin_approval(관리자 승인제)
    "sample_mode": "1",                 # 1=샘플 데이터 모드
    "llm_enabled": "0",                 # 1=LLM 보조 사용(API 키 필요)
    "operator_name": "담당자",           # 승인자로 기록될 이름(로그인 없음)
    "anomaly_yoy_ratio": "0.5",         # 전년 대비 변동률 이상치 기준
    "anomaly_z": "3.0",                 # 타 직원 대비 z-score 이상치 기준
}


def to_rel(path, base: Path = BASE_DIR) -> str:
    """절대 경로 → 프로젝트 기준 상대 경로(posix). 프로젝트 밖이면 예외."""
    p = Path(path).resolve()
    return p.relative_to(base.resolve()).as_posix()


def from_rel(rel: str, base: Path = BASE_DIR) -> Path:
    """상대 경로 → 절대 경로. 프로젝트 밖으로 나가면 예외."""
    p = (base / rel).resolve()
    p.relative_to(base.resolve())  # 밖이면 ValueError
    return p
