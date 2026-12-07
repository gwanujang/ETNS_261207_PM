"""APScheduler: 매일 개정 수집(시행일 도래 확인 포함), 5분마다 ESRM 아웃박스 재전송."""
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.db import connect, dumps, now_str
from app.services import esrm_service, settings_service, tracker

log = logging.getLogger(__name__)
_scheduler = None
_db_path = None


def _job(job_type, fn):
    conn = connect(_db_path)
    jid = conn.execute("INSERT INTO jobs(job_type, status, started_at) VALUES (?,?,?)", (job_type, "running", now_str())).lastrowid
    conn.commit()
    try:
        result = fn(conn)
        conn.execute("UPDATE jobs SET status='done', result=?, finished_at=? WHERE id=?", (dumps(result), now_str(), jid))
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.execute("UPDATE jobs SET status='failed', error=?, finished_at=? WHERE id=?", (str(e)[:500], now_str(), jid))
        conn.commit()
        log.exception("%s 실패", job_type)
    finally:
        conn.close()


def collect_job():
    _job("collect", lambda c: tracker.collect(c, "system(스케줄러)"))


def outbox_job():
    _job("outbox", lambda c: {"retried": esrm_service.retry_failed(c)})


def _collect_trigger(conn):
    hh, mm = (settings_service.get(conn, "collect_time") or "07:00").split(":")
    return CronTrigger(hour=int(hh), minute=int(mm))


def start(db_path):
    global _scheduler, _db_path
    if _scheduler:
        return _scheduler
    _db_path = db_path
    conn = connect(db_path)
    try:
        trig = _collect_trigger(conn)
    finally:
        conn.close()
    _scheduler = BackgroundScheduler(timezone="Asia/Seoul")
    _scheduler.add_job(collect_job, trig, id="collect", replace_existing=True)
    _scheduler.add_job(outbox_job, "interval", minutes=5, id="outbox", replace_existing=True)
    _scheduler.start()
    return _scheduler


def reschedule(conn):
    if _scheduler:
        _scheduler.reschedule_job("collect", trigger=_collect_trigger(conn))
