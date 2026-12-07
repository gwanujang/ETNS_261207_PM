"""APScheduler: 매일 아침 지정 시각에 모니터링 실행."""
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.db import connect
from app.services import settings_service

log = logging.getLogger(__name__)
JOB_ID = "morning_briefing"
_scheduler = None


def _job(db_path):
    from app.services.monitor.pipeline import run_monitor
    conn = connect(db_path)
    try:
        run_monitor(conn, actor="scheduler")
    except Exception:
        log.exception("아침 브리핑 작업 실패")
    finally:
        conn.close()


def _parse_time(hhmm: str):
    try:
        h, m = (int(x) for x in (hhmm or "08:30").split(":"))
        if 0 <= h < 24 and 0 <= m < 60:
            return h, m
    except ValueError:
        pass
    return 8, 30


def start(db_path):
    global _scheduler
    if _scheduler and _scheduler.running:
        return _scheduler
    _scheduler = BackgroundScheduler(timezone="Asia/Seoul")
    _scheduler.start()
    reschedule(db_path)
    return _scheduler


def reschedule(db_path):
    if not _scheduler:
        return None
    conn = connect(db_path)
    try:
        h, m = _parse_time(settings_service.get(conn, "briefing_time"))
    finally:
        conn.close()
    _scheduler.add_job(_job, CronTrigger(hour=h, minute=m), args=[str(db_path)], id=JOB_ID,
                       replace_existing=True, misfire_grace_time=3600, coalesce=True)
    return next_run()


def next_run():
    if not _scheduler:
        return None
    job = _scheduler.get_job(JOB_ID)
    return job.next_run_time.strftime("%Y-%m-%d %H:%M") if job and job.next_run_time else None


def shutdown():
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
