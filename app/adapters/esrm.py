"""ESRM 어댑터. MVP는 모의 ESRM 테이블(MockDbEsrmAdapter). API·파일 방식은 같은 인터페이스로 교체한다."""
import json

from app.db import dumps, now_str, one, rows
from config.settings import STORAGE_DIR


class EsrmAdapter:
    name = "base"

    def list_requests(self, conn, client_code=None):
        raise NotImplementedError

    def get_request(self, conn, request_no):
        raise NotImplementedError

    def record_event(self, conn, request_no, event_type, payload, outbox_id):
        raise NotImplementedError


class MockDbEsrmAdapter(EsrmAdapter):
    """ESRM 요청 건 형식을 본뜬 로컬 테이블에 기록."""
    name = "mock"

    def list_requests(self, conn, client_code=None):
        if client_code:
            return rows(conn, "SELECT * FROM esrm_mock_requests WHERE client_code=? ORDER BY requested_at DESC", (client_code,))
        return rows(conn, "SELECT * FROM esrm_mock_requests ORDER BY requested_at DESC")

    def get_request(self, conn, request_no):
        return one(conn, "SELECT * FROM esrm_mock_requests WHERE request_no=?", (request_no,))

    def record_event(self, conn, request_no, event_type, payload, outbox_id):
        conn.execute("INSERT INTO esrm_mock_events(request_no, event_type, occurred_at, payload, outbox_id) VALUES (?,?,?,?,?)",
                     (request_no, event_type, now_str(), dumps(payload), outbox_id))


class FileEsrmAdapter(MockDbEsrmAdapter):
    """파일 내보내기 방식: 이벤트를 JSON Lines로 내보낸다(가져오기는 후속 단계). 요청 목록은 모의 테이블을 쓴다."""
    name = "file"

    def record_event(self, conn, request_no, event_type, payload, outbox_id):
        out = STORAGE_DIR / "esrm_export"
        out.mkdir(parents=True, exist_ok=True)
        line = {"outbox_id": outbox_id, "request_no": request_no, "event_type": event_type, "payload": payload,
                "exported_at": now_str()}
        with (out / f"esrm_events_{now_str()[:10]}.jsonl").open("a", encoding="utf-8") as fp:
            fp.write(json.dumps(line, ensure_ascii=False) + "\n")


class ApiEsrmAdapter(MockDbEsrmAdapter):
    """실제 ESRM API 연동(후속 단계). 지금은 전송 실패로 처리되어 아웃박스에 남는다."""
    name = "api"

    def record_event(self, conn, request_no, event_type, payload, outbox_id):
        raise NotImplementedError("ESRM API 연동은 후속 단계입니다(아웃박스에 보관됨)")


ADAPTERS = {"mock": MockDbEsrmAdapter, "file": FileEsrmAdapter, "api": ApiEsrmAdapter}


def get_adapter(name: str) -> EsrmAdapter:
    return ADAPTERS.get(name or "mock", MockDbEsrmAdapter)()
