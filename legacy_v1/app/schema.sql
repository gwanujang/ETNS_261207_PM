PRAGMA foreign_keys = ON;

-- 기준 룰: 버전별 행. 수정은 새 버전 INSERT, 기존 행은 status만 바뀐다.
CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    item_name TEXT NOT NULL,
    target_condition TEXT,            -- JSON
    formula TEXT NOT NULL,            -- JSON (산식·한도)
    tax_year INTEGER NOT NULL,
    effective_date TEXT,
    source_ref TEXT,
    source_url TEXT,
    status TEXT NOT NULL DEFAULT 'active',   -- active / superseded / pending_approval / draft
    apply_mode TEXT NOT NULL DEFAULT 'auto', -- auto / admin_approval
    approver TEXT,
    approved_at TEXT,
    is_sample INTEGER NOT NULL DEFAULT 1,
    needs_interpretation INTEGER NOT NULL DEFAULT 0,
    keywords TEXT,                    -- JSON 배열 (영향 룰 추천용)
    verified_at TEXT,
    change_note TEXT,
    origin TEXT NOT NULL DEFAULT 'seed',     -- seed / manual_edit / monitor / rollback
    origin_ref INTEGER,
    created_at TEXT NOT NULL,
    UNIQUE (rule_id, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_rules_active ON rules(rule_id, tax_year) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,           -- official / secondary
    trust_grade TEXT NOT NULL,        -- A / B / C
    url TEXT,
    collector_type TEXT NOT NULL,     -- rss / html / manual / sample
    parse_config TEXT,                -- JSON
    enabled INTEGER NOT NULL DEFAULT 1,
    last_checked_at TEXT,
    last_status TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS source_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    title TEXT NOT NULL,
    url TEXT,
    content_text TEXT,
    content_hash TEXT NOT NULL UNIQUE,
    published_at TEXT,
    stage TEXT NOT NULL,              -- detected / candidate / resolved / confirmed / effective
    stage_reason TEXT,
    promulgation_date TEXT,
    effective_date TEXT,
    tax_year INTEGER,
    summary TEXT,
    summary_by TEXT,                  -- rule / llm
    proposed_changes TEXT,            -- JSON 배열
    apply_state TEXT NOT NULL DEFAULT 'none', -- none / pending_value / pending_approval / applied / rejected
    is_sample INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS item_impacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES source_items(id),
    rule_id TEXT NOT NULL,
    suggested_by TEXT NOT NULL,       -- rule / llm / structured
    confidence TEXT,
    resulting_rule_version INTEGER,
    created_at TEXT NOT NULL,
    UNIQUE (item_id, rule_id)
);

CREATE TABLE IF NOT EXISTS item_stage_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES source_items(id),
    from_stage TEXT,
    to_stage TEXT NOT NULL,
    reason TEXT,
    changed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS briefings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    briefing_date TEXT NOT NULL UNIQUE,
    confirmed_count INTEGER NOT NULL DEFAULT 0,
    candidate_count INTEGER NOT NULL DEFAULT 0,
    detected_count INTEGER NOT NULL DEFAULT 0,
    payload TEXT,                     -- JSON
    run_status TEXT,
    generated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT,
    updated_by TEXT
);

CREATE TABLE IF NOT EXISTS review_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_code TEXT NOT NULL UNIQUE,
    original_filename TEXT NOT NULL,
    stored_path TEXT NOT NULL,        -- 프로젝트 기준 상대 경로
    file_sha256 TEXT NOT NULL,
    tax_year INTEGER NOT NULL,
    status TEXT NOT NULL,             -- done / failed
    status_message TEXT,
    rule_snapshot TEXT,               -- JSON {rule_id: version}
    result_hash TEXT,
    error_count INTEGER NOT NULL DEFAULT 0,
    total_impact INTEGER NOT NULL DEFAULT 0,
    current_revised_path TEXT,
    revision_no INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES review_runs(id),
    seq INTEGER NOT NULL,
    check_type TEXT NOT NULL,         -- CALC / RULE / INPUT / ANOMALY
    sheet TEXT NOT NULL,
    cell TEXT NOT NULL,
    row_key TEXT,
    field TEXT,
    error_code TEXT NOT NULL,
    description TEXT NOT NULL,
    explanation TEXT,
    rule_id TEXT,
    rule_version INTEGER,
    source_ref TEXT,
    source_url TEXT,
    current_value TEXT,
    suggested_value TEXT,
    impact_amount INTEGER,
    confidence TEXT NOT NULL,         -- high / medium / low
    requires_confirm INTEGER NOT NULL DEFAULT 1,
    confirm_reasons TEXT,             -- JSON 배열
    status TEXT NOT NULL DEFAULT 'pending', -- pending / approved / skipped / fixed
    decided_by TEXT,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS fix_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    finding_id INTEGER NOT NULL REFERENCES review_findings(id),
    run_id INTEGER NOT NULL REFERENCES review_runs(id),
    sheet TEXT NOT NULL,
    cell TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    rule_id TEXT,
    rule_version INTEGER,
    approver TEXT,
    applied_at TEXT NOT NULL,
    method TEXT NOT NULL,             -- manual / bulk / auto
    revised_file TEXT NOT NULL,
    reverted INTEGER NOT NULL DEFAULT 0,
    reverted_at TEXT,
    reverted_by TEXT
);

-- 감사 로그: append-only
CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target_type TEXT,
    target_id TEXT,
    detail TEXT,
    result TEXT NOT NULL DEFAULT 'ok'
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_logs
BEGIN SELECT RAISE(ABORT, 'audit_logs is append-only'); END;

-- 룰 행은 삭제 금지, 내용 컬럼 수정 금지(상태 전환만 허용)
CREATE TRIGGER IF NOT EXISTS rules_no_delete BEFORE DELETE ON rules
BEGIN SELECT RAISE(ABORT, 'rules are versioned; delete is not allowed'); END;
CREATE TRIGGER IF NOT EXISTS rules_content_immutable BEFORE UPDATE OF
    rule_id, version, item_name, target_condition, formula, tax_year, effective_date,
    source_ref, source_url, is_sample, needs_interpretation, keywords, origin, created_at ON rules
BEGIN SELECT RAISE(ABORT, 'rule content is immutable; create a new version'); END;
