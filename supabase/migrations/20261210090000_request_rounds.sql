-- 문서 = 고객사·귀속연도 1건, ESRM 요청은 회차(검수 → 재검수). 원본: app/schema.sql, data/seed/esrm_mock_requests.json
ALTER TABLE documents ADD COLUMN IF NOT EXISTS latest_request_no TEXT;
ALTER TABLE esrm_mock_requests ADD COLUMN IF NOT EXISTS tax_year INTEGER;

-- 모의(가상) 요청 데이터 바로잡기: 귀속연도 명시, 검수 전에 들어온 재검수는 취소, 같은 해 두 번째 검수는 마감 후 재검수로
UPDATE esrm_mock_requests SET tax_year = CAST(substr(request_no, 4, 4) AS INTEGER)
 WHERE tax_year IS NULL AND request_no LIKE 'SR-____-%';
UPDATE esrm_mock_requests SET status = '취소' WHERE request_no IN ('SR-2026-000102', 'SR-2026-000108') AND status = '접수';
UPDATE esrm_mock_requests SET request_type = '연말정산 재검수', requested_at = '2026-12-09 09:00:00'
 WHERE request_no = 'SR-2026-000104' AND request_type = '연말정산 검수';
INSERT INTO esrm_mock_requests(request_no, client_code, client_name, request_type, requested_at, requester, assignee, status, due_date, tax_year)
VALUES ('SR-2026-000109', 'C001', '가나상사(가상)', '연말정산 검수(전년 경정)', '2026-12-03 10:00:00', '고객사 담당', '담당자', '접수', '2027-01-15', 2025)
ON CONFLICT (request_no) DO NOTHING;
