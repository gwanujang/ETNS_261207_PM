-- v2.2 P5 문서 마감: 마감된 문서는 기준 변경 재검수가 결과를 덮어쓰지 않고 '정정 검토 대상' 이슈(rule_id=CORRECTION)를 만든다.
-- 원본: app/schema.sql
ALTER TABLE documents ADD COLUMN IF NOT EXISTS closed_at TEXT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS closed_by TEXT;
