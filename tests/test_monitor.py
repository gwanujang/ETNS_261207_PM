"""매일 새벽 자동 확인 + 우측 하단 세법 변경 알림."""
from datetime import date

import pytest

from app.adapters.law import ADAPTERS, LawSourceError
from app.services import monitor, notify, settings_service


@pytest.fixture()
def fixed_day(monkeypatch, conn):
    monkeypatch.setattr(monitor, "kst_today", lambda: date(2026, 12, 9))
    settings_service.set_value(conn, "sample_clock", "2026-12-09", "test")
    conn.commit()


def _user(conn, name):
    return dict(conn.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone())


def test_cron_requires_secret(app, monkeypatch):
    c = app.test_client()
    assert c.get("/api/cron/daily").status_code == 403            # 비밀값 없음 → 거부(로그인 화면으로도 안 감)
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    assert c.get("/api/cron/daily", headers={"Authorization": "Bearer nope"}).status_code == 403


def test_cron_runs_daily_check(app, conn, fixed_day, monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    r = app.test_client().get("/api/cron/daily", headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200 and r.json["ok"] and r.json["trigger"] == "cron"
    assert r.json["transitions"] > 0                                 # 처음 확인: 12-09까지의 가상 이벤트
    job = conn.execute("SELECT * FROM jobs WHERE job_type='daily_monitor' ORDER BY id DESC").fetchone()
    assert job["status"] == "done"
    # 같은 날 다시 돌려도 새 소식·중복 알림 없음
    n_before = conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]
    again = monitor.run_daily(conn)
    assert again["transitions"] == 0 and again["new_events"] == 0
    assert conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0] == n_before


def test_next_morning_brings_new_virtual_change_and_toast(app, conn, fixed_day, admin, operator):
    monitor.run_daily(conn)
    op = _user(conn, "operator")
    notify.dismiss_toasts(conn, op, notify.toasts(conn, op)["max_id"])  # 지난 소식은 이미 닫아 둔 상태
    conn.commit()
    assert notify.toasts(conn, op)["items"] == []
    # 다음 날(12-10) 새벽 확인 재현 → 가상 신규 의안(근로소득공제) 감지
    r = admin.post("/amendments/clock", data={"_csrf": admin.tok, "days": "1"})
    assert r.status_code == 302
    assert settings_service.get(conn, "sample_clock") == "2026-12-10"
    t = notify.toasts(conn, op)
    assert any("근로소득공제" in n["title"] for n in t["items"])
    page = operator.get("/work").data.decode()                        # 모든 화면 우측 하단 [기준] 패널의 '세법 새 소식'
    assert "lawToast" in page and "근로소득공제" in page and "가상 샘플" in page and 'class="dot"' in page
    # [확인]: 새 소식 표시만 사라지고 알림은 '안 읽음'으로 남는다
    operator.post("/notifications/dismiss-toasts", data={"_csrf": operator.tok, "upto": str(t["max_id"])})
    assert "lawToast" not in operator.get("/work").data.decode()
    unread = notify.list_for(conn, op, kind="stage_change", unread_only=True)
    nid = next(n for n in unread if "근로소득공제" in n["title"])
    news = operator.get("/news").data.decode()
    assert "새 소식" in news and "다음 확인 예정" in news and "모의 데이터" in news
    # 상세를 열면 읽음 처리 + 열람 기록
    operator.get(nid["link"])
    assert not any(n["id"] == nid["id"] for n in notify.list_for(conn, op, kind="stage_change", unread_only=True))
    operator.get(nid["link"])                                         # 30분 안 재열람은 한 번으로
    assert conn.execute("SELECT COUNT(*) FROM audit_logs WHERE action='AMENDMENT_VIEW' AND actor=?",
                        (op["display_name"],)).fetchone()[0] == 1


def test_source_failure_retries_and_shows_error(app, conn, fixed_day, monkeypatch):
    calls = []

    class Broken:
        def fetch_changes(self, today, laws):
            calls.append(1)
            raise LawSourceError("sample 호출 실패: Timeout")

    monkeypatch.setitem(ADAPTERS, "sample", Broken)
    monkeypatch.setattr("app.services.tracker.time.sleep", lambda s: None)
    r = monitor.run_daily(conn)
    assert len(calls) == monitor.RETRIES and "sample" in r["errors"]
    assert conn.execute("SELECT status FROM jobs WHERE job_type='daily_monitor' ORDER BY id DESC").fetchone()[0] == "failed"
    assert monitor.status(conn)["last_auto_status"] == "failed"
    src = conn.execute("SELECT last_error FROM law_sources WHERE code='sample'").fetchone()
    assert "3/3" in src["last_error"]
