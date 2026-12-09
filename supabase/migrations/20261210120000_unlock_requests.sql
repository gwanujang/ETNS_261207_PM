-- 담당자의 마감 해제 요청(관리자 첫 화면 '결정 대기'에 올라온다). 원본: app/schema.sql
ALTER TABLE documents ADD COLUMN IF NOT EXISTS unlock_requested_at TEXT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS unlock_requested_by TEXT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS unlock_reason TEXT;
