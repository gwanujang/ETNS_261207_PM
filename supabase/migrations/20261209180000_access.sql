-- v2.2 P4 고객사별 접근 권한: 담당자-고객사 배정, 계정 사용 중지
-- 원본: app/schema.sql. 검사는 앱 코드(app/services/access.py)가 한다(서버는 DB 소유자로 접속, RLS는 REST API 차단용).

ALTER TABLE users ADD COLUMN IF NOT EXISTS disabled_at TEXT;

CREATE TABLE IF NOT EXISTS user_clients (
    user_id BIGINT NOT NULL REFERENCES users(id),
    client_code TEXT NOT NULL,
    granted_by TEXT,
    granted_at TEXT NOT NULL,
    PRIMARY KEY (user_id, client_code)
);

ALTER TABLE user_clients ENABLE ROW LEVEL SECURITY;

-- 배포 직후 지금 담당자가 보던 문서를 갑자기 못 보지 않도록: 기존 담당자에게 기존 고객사를 모두 배정한다.
-- 이후 좁히는 것은 관리자가 [관리 > 사용자·고객사 배정]에서 한다.
INSERT INTO user_clients(user_id, client_code, granted_by, granted_at)
SELECT u.id, c.client_code, 'migration', to_char(now() AT TIME ZONE 'Asia/Seoul', 'YYYY-MM-DD HH24:MI:SS')
FROM users u
CROSS JOIN (SELECT client_code FROM esrm_mock_requests WHERE request_no <> 'SYS-RULE' UNION SELECT client_code FROM documents) c
WHERE u.role = 'operator'
ON CONFLICT DO NOTHING;
