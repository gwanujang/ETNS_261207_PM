-- PRD v2.0 스키마 (SQLite). 시각은 로컬 ISO8601 문자열.

-- ── 인증·설정·감사·잡 ─────────────────────────────────────
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('operator','admin')),
    must_change_pw INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT,
    updated_by TEXT
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    actor TEXT,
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

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL,
    params TEXT,
    result TEXT,
    started_at TEXT,
    finished_at TEXT,
    error TEXT
);

-- ── 모듈 1: 개정 추적 ─────────────────────────────────────
CREATE TABLE IF NOT EXISTS law_sources (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_success_at TEXT,
    last_error TEXT,
    last_error_at TEXT
);

CREATE TABLE IF NOT EXISTS law_raw_events (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES law_sources(id),
    source_key TEXT NOT NULL,
    payload TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    item_id INTEGER REFERENCES amendment_items(id),
    UNIQUE (source_key, content_hash)
);

CREATE TABLE IF NOT EXISTS amendment_items (
    id INTEGER PRIMARY KEY,
    item_key TEXT NOT NULL UNIQUE,
    law_name TEXT,
    title TEXT,
    summary TEXT,
    bill_no TEXT,
    promulgation_no TEXT,
    stage TEXT NOT NULL DEFAULT 'detected',
    closed_reason TEXT,
    hold_reason TEXT,
    proposed_date TEXT,
    pre_announce_date TEXT,
    pre_announce_end_date TEXT,
    committee_passed_date TEXT,
    plenary_passed_date TEXT,
    cabinet_passed_date TEXT,
    promulgation_date TEXT,
    effective_date TEXT,
    tax_year INTEGER,
    tax_year_suggested INTEGER,
    tax_year_confirmed_by TEXT,
    tax_year_confirmed_at TEXT,
    old_new TEXT,
    articles TEXT,
    structured_changes TEXT,
    is_sample INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS amendment_stage_history (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES amendment_items(id),
    from_stage TEXT,
    to_stage TEXT NOT NULL,
    occurred_on TEXT NOT NULL,
    evidence TEXT,
    reason TEXT,
    changed_by TEXT NOT NULL DEFAULT 'system',
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS amendment_rule_links (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES amendment_items(id),
    rule_id TEXT NOT NULL,
    param_key TEXT NOT NULL,
    link_method TEXT NOT NULL,
    UNIQUE (item_id, rule_id, param_key)
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    item_id INTEGER REFERENCES amendment_items(id),
    to_stage TEXT,
    title TEXT NOT NULL,
    body TEXT,
    link TEXT,
    target_role TEXT NOT NULL DEFAULT 'all',
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_notif_stage ON notifications(item_id, to_stage)
    WHERE kind = 'stage_change';

CREATE TABLE IF NOT EXISTS notification_reads (
    notification_id INTEGER NOT NULL REFERENCES notifications(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    read_at TEXT NOT NULL,
    PRIMARY KEY (notification_id, user_id)
);

-- ── 모듈 1: 기준 DB ───────────────────────────────────────
CREATE TABLE IF NOT EXISTS rules (
    rule_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    description TEXT,
    is_eligibility INTEGER NOT NULL DEFAULT 0,
    auto_fixable INTEGER NOT NULL DEFAULT 0,
    base_confidence REAL NOT NULL,
    source_ref TEXT,
    source_doc TEXT
);

CREATE TABLE IF NOT EXISTS rule_set_versions (
    id INTEGER PRIMARY KEY,
    tax_year INTEGER NOT NULL,
    version_no INTEGER NOT NULL,
    label TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('draft','testing','active','superseded','blocked')),
    origin TEXT NOT NULL CHECK (origin IN ('seed','proposal','auto_apply','rollback','manual')),
    origin_ref INTEGER,
    approved_by TEXT,
    approved_at TEXT,
    activated_at TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (tax_year, version_no)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_ruleset_active ON rule_set_versions(tax_year) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS rule_params (
    id INTEGER PRIMARY KEY,
    rule_set_version_id INTEGER NOT NULL REFERENCES rule_set_versions(id),
    rule_id TEXT NOT NULL REFERENCES rules(rule_id),
    rule_version INTEGER NOT NULL,
    param_key TEXT NOT NULL,
    value TEXT NOT NULL,
    unit TEXT,
    source_ref TEXT,
    source_url TEXT,
    source_doc TEXT,
    is_sample INTEGER NOT NULL DEFAULT 1,
    verified_by TEXT,
    verified_at TEXT,
    changed_at TEXT,
    UNIQUE (rule_set_version_id, rule_id, param_key)
);
-- 활성화된(active/superseded) 버전의 파라미터는 변경 금지: 새 버전으로만 바꾼다.
CREATE TRIGGER IF NOT EXISTS params_immutable BEFORE UPDATE ON rule_params
WHEN (SELECT status FROM rule_set_versions WHERE id = OLD.rule_set_version_id) IN ('active','superseded')
BEGIN SELECT RAISE(ABORT, 'rule_params of an activated version are immutable'); END;
CREATE TRIGGER IF NOT EXISTS params_no_delete BEFORE DELETE ON rule_params
WHEN (SELECT status FROM rule_set_versions WHERE id = OLD.rule_set_version_id) IN ('active','superseded')
BEGIN SELECT RAISE(ABORT, 'rule_params of an activated version are immutable'); END;

CREATE TABLE IF NOT EXISTS rule_change_proposals (
    id INTEGER PRIMARY KEY,
    item_id INTEGER REFERENCES amendment_items(id),
    tax_year INTEGER NOT NULL,
    base_version_id INTEGER NOT NULL REFERENCES rule_set_versions(id),
    kind TEXT NOT NULL DEFAULT 'amendment',
    status TEXT NOT NULL CHECK (status IN ('draft','approved','rejected','testing','blocked','applied')),
    drafter TEXT NOT NULL,
    diff TEXT NOT NULL,
    expected_updates TEXT NOT NULL DEFAULT '[]',
    note TEXT,
    created_at TEXT NOT NULL,
    reviewed_by TEXT,
    reviewed_at TEXT,
    result_version_id INTEGER REFERENCES rule_set_versions(id)
);

CREATE TABLE IF NOT EXISTS regression_cases (
    id INTEGER PRIMARY KEY,
    case_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'rule' CHECK (kind IN ('rule','doc')),
    rule_id TEXT REFERENCES rules(rule_id),
    name TEXT NOT NULL,
    tax_year INTEGER NOT NULL,
    input TEXT NOT NULL,
    expected TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS regression_runs (
    id INTEGER PRIMARY KEY,
    proposal_id INTEGER REFERENCES rule_change_proposals(id),
    candidate_version_id INTEGER NOT NULL REFERENCES rule_set_versions(id),
    status TEXT NOT NULL,
    total INTEGER NOT NULL DEFAULT 0,
    passed INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    accepted INTEGER NOT NULL DEFAULT 0,
    failures TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

-- ── 모듈 2·3: 검수·수정 ───────────────────────────────────
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    esrm_request_no TEXT NOT NULL,
    client_code TEXT NOT NULL,
    tax_year INTEGER NOT NULL,
    original_name TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    uploaded_by TEXT,
    uploaded_at TEXT NOT NULL,
    deleted_at TEXT,          -- 관리자 삭제(소프트 삭제): 목록·재검수에서 빠지고 기록은 남는다
    deleted_by TEXT,
    closed_at TEXT,   -- v2.2 P5 마감: 기준 변경 재검수가 결과를 덮어쓰지 않고 '정정 검토 대상' 이슈를 만든다
    closed_by TEXT,
    latest_request_no TEXT,  -- 마지막으로 새 판을 넣은 ESRM 요청(재검수 등). 문서는 고객사·귀속연도마다 하나, 요청은 회차
    unlock_requested_at TEXT,  -- 담당자의 마감 해제 요청(관리자 결정 대기). 마감 해제하면 비운다
    unlock_requested_by TEXT,
    unlock_reason TEXT
);

CREATE TABLE IF NOT EXISTS inspection_runs (
    id INTEGER PRIMARY KEY,
    run_code TEXT NOT NULL UNIQUE,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    trigger TEXT NOT NULL CHECK (trigger IN ('upload','rule_update','manual')),
    parent_run_id INTEGER REFERENCES inspection_runs(id),
    rule_set_version_id INTEGER NOT NULL REFERENCES rule_set_versions(id),
    rule_snapshot TEXT NOT NULL,
    result_hash TEXT,
    finding_count INTEGER NOT NULL DEFAULT 0,
    employee_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS findings (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES inspection_runs(id),
    seq INTEGER NOT NULL,
    rule_id TEXT NOT NULL,
    rule_version INTEGER NOT NULL,
    sheet TEXT NOT NULL,
    cell TEXT NOT NULL,
    column_key TEXT,
    row_key_masked TEXT,
    related TEXT,
    message_vars TEXT,
    description TEXT NOT NULL,
    description_by TEXT NOT NULL DEFAULT 'template',
    param_refs TEXT,
    source_ref TEXT,
    source_url TEXT,
    current_value TEXT,
    suggested_value TEXT,
    impact_amount INTEGER,
    confidence_score REAL NOT NULL,
    confidence_grade TEXT NOT NULL,
    auto_excluded_reasons TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    decided_by TEXT,
    decided_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_findings_run ON findings(run_id);

CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    version_no INTEGER NOT NULL,
    file_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT,
    UNIQUE (document_id, version_no)
);

CREATE TABLE IF NOT EXISTS change_log (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    finding_id INTEGER REFERENCES findings(id),
    revision_id INTEGER NOT NULL REFERENCES revisions(id),
    sheet TEXT NOT NULL,
    cell TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    original_suggestion TEXT,
    rule_id TEXT,
    rule_version INTEGER,
    rule_set_label TEXT,
    method TEXT NOT NULL CHECK (method IN ('confirm','bulk','auto','manual_edited','revert')),
    reverts_change_id INTEGER REFERENCES change_log(id),
    actor TEXT,
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS changelog_no_update BEFORE UPDATE ON change_log
BEGIN SELECT RAISE(ABORT, 'change_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS changelog_no_delete BEFORE DELETE ON change_log
BEGIN SELECT RAISE(ABORT, 'change_log is append-only'); END;

CREATE TABLE IF NOT EXISTS dependent_index (
    id INTEGER PRIMARY KEY,
    client_code TEXT NOT NULL,
    tax_year INTEGER NOT NULL,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    employee_hash TEXT NOT NULL,
    dependent_hash TEXT NOT NULL,
    relation_code TEXT,
    basic_deduction INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_depidx ON dependent_index(client_code, tax_year, dependent_hash);

CREATE TABLE IF NOT EXISTS reinspect_results (
    id INTEGER PRIMARY KEY,
    rule_set_version_id INTEGER NOT NULL REFERENCES rule_set_versions(id),
    document_id INTEGER NOT NULL REFERENCES documents(id),
    prev_run_id INTEGER NOT NULL REFERENCES inspection_runs(id),
    new_run_id INTEGER NOT NULL REFERENCES inspection_runs(id),
    changed INTEGER NOT NULL,
    diff TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- ── 모듈 4: ESRM ──────────────────────────────────────────
CREATE TABLE IF NOT EXISTS esrm_mock_requests (
    request_no TEXT PRIMARY KEY,
    client_code TEXT NOT NULL,
    client_name TEXT NOT NULL,
    request_type TEXT NOT NULL,
    requested_at TEXT NOT NULL,
    requester TEXT,
    assignee TEXT,
    status TEXT NOT NULL,
    due_date TEXT,
    tax_year INTEGER   -- 귀속연도(없으면 접수일로 추정)
);

CREATE TABLE IF NOT EXISTS esrm_mock_events (
    id INTEGER PRIMARY KEY,
    request_no TEXT NOT NULL,
    event_type TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    outbox_id INTEGER
);

CREATE TABLE IF NOT EXISTS esrm_outbox (
    id INTEGER PRIMARY KEY,
    request_no TEXT NOT NULL,
    client_code TEXT,
    event_type TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending','sent','failed','rejected')),
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    sent_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_outbox_req ON esrm_outbox(request_no, created_at);

-- ── 작업 화면(v2.1) ───────────────────────────────────────
-- 건너뛴 오류(룰·셀·현재 값 단위). 값이 바뀌면 다시 나타난다.
CREATE TABLE IF NOT EXISTS work_skips (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    finding_key TEXT NOT NULL,
    actor TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (document_id, finding_key)
);
-- 문서별 남은 오류 요약(내 문서 목록용 캐시)
CREATE TABLE IF NOT EXISTS work_summary (
    document_id INTEGER PRIMARY KEY REFERENCES documents(id),
    open_count INTEGER NOT NULL,
    stage1 INTEGER NOT NULL,
    stage2 INTEGER NOT NULL,
    revision_no INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
-- 사용자별 표시 상태(첫 로그인 안내 등)
CREATE TABLE IF NOT EXISTS user_prefs (
    user_id INTEGER NOT NULL REFERENCES users(id),
    key TEXT NOT NULL,
    value TEXT,
    PRIMARY KEY (user_id, key)
);

-- 저장 파일(원본·수정본 엑셀) 사본: Postgres(Supabase) 모드에서 서버 디스크가 지워져도 되살리기 위함
CREATE TABLE IF NOT EXISTS file_blobs (
    path TEXT PRIMARY KEY,
    data BLOB NOT NULL,
    updated_at TEXT NOT NULL
);

-- ── 오류 추적(v2.2) ───────────────────────────────────────
-- 이슈: 검수 실행·수정본이 바뀌어도 이어지는 오류 단위. 열쇠 = 룰|시트|칸|종류(현재 값 제외).
-- 해결(resolved)은 재검수 결과로만 바뀐다(버튼·회신만으로는 해결되지 않음).
CREATE TABLE IF NOT EXISTS issues (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    issue_key TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    stage INTEGER NOT NULL,
    sheet_key TEXT NOT NULL,
    cell TEXT,
    emp_masked TEXT,
    emp_hash TEXT,            -- 직원 묶음용(사번 HMAC). 같은 직원의 보완 요청을 하나로 합친다
    verdict TEXT NOT NULL,
    owner TEXT NOT NULL,
    owner_overridden INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_version_id INTEGER,
    resolved_at TEXT,
    resolved_by TEXT,
    reopen_count INTEGER NOT NULL DEFAULT 0,
    due_date TEXT,
    UNIQUE (document_id, issue_key)
);
CREATE INDEX IF NOT EXISTS ix_issues_doc ON issues(document_id, status);
-- 이슈 타임라인(추가만 가능)
CREATE TABLE IF NOT EXISTS issue_events (
    id INTEGER PRIMARY KEY,
    issue_id INTEGER NOT NULL REFERENCES issues(id),
    ts TEXT NOT NULL,
    actor TEXT,
    kind TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS ix_issue_events ON issue_events(issue_id, id);
CREATE TRIGGER IF NOT EXISTS issue_events_no_update BEFORE UPDATE ON issue_events
BEGIN SELECT RAISE(ABORT, 'issue_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS issue_events_no_delete BEFORE DELETE ON issue_events
BEGIN SELECT RAISE(ABORT, 'issue_events is append-only'); END;

-- 확인·보완 요청(v2.2 P2). 실제 발송은 하지 않는다: 직접 전달 기록(manual) 또는 ESRM 모의 기록(esrm_mock).
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY,
    document_id INTEGER NOT NULL REFERENCES documents(id),
    request_no TEXT,
    target TEXT NOT NULL CHECK (target IN ('employee','client')),
    recipient_label TEXT,
    channel TEXT NOT NULL CHECK (channel IN ('manual','esrm_mock')),
    body TEXT NOT NULL,
    due_date TEXT,
    status TEXT NOT NULL CHECK (status IN ('sent','replied','closed','cancelled')),
    created_by TEXT,
    created_at TEXT NOT NULL,
    reply_text TEXT,
    replied_at TEXT,
    replied_by TEXT,
    closed_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_requests_doc ON requests(document_id, status);
CREATE TABLE IF NOT EXISTS request_issues (
    request_id INTEGER NOT NULL REFERENCES requests(id),
    issue_id INTEGER NOT NULL REFERENCES issues(id),
    PRIMARY KEY (request_id, issue_id)
);

-- v2.2 P4: 담당자별 고객사 배정(관리자는 전체). 배정이 없는 담당자는 문서를 보지 못한다.
CREATE TABLE IF NOT EXISTS user_clients (
    user_id INTEGER NOT NULL REFERENCES users(id),
    client_code TEXT NOT NULL,
    granted_by TEXT,
    granted_at TEXT NOT NULL,
    PRIMARY KEY (user_id, client_code)
);
