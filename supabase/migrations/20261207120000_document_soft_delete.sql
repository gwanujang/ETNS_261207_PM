-- 관리자 문서 삭제(소프트 삭제): 목록·재검수에서 빠지고 검수·수정 기록은 그대로 남는다
ALTER TABLE documents ADD COLUMN IF NOT EXISTS deleted_at TEXT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS deleted_by TEXT;
