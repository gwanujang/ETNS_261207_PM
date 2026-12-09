"""세법 변경 자동 확인(매일 새벽). 사용자가 접속하지 않아도 서버가 돌린다.

- 운영(Vercel): vercel.json의 Cron이 매일 06:00(KST)에 /api/cron/daily 를 호출한다(CRON_SECRET으로 보호).
  Vercel 무료 플랜은 하루 1회, 정해진 시각대 안에서 실행된다.
- 로컬: run.py가 같은 함수를 매일 06:00 이후 한 번 부른다(가벼운 백그라운드 스레드).
- 한 번 돌 때: 개정 수집(출처별 최대 3회 재시도) → 실패한 ESRM 기록 재전송. 결과는 jobs 테이블에 남는다.
- 샘플 모드에서는 가상 이벤트(data/sample_law_events)만 읽는다. 실제 법제처·국회 API는 연결하지 않았다(모의).
"""
import threading
import time
from datetime import datetime, timedelta

from app.db import connect, dumps, loads, now_dt, now_str, one
from app.services import audit, esrm_service, settings_service, tracker

RUN_HOUR = 6            # KST 06:00
RETRIES = 3
JOB_TYPE = "daily_monitor"


def kst_today():
    return (datetime.utcnow() + timedelta(hours=9)).date()


def _sync_sample_clock(conn, actor, days=0):
    """샘플 모드: 샘플 시계가 실제 날짜(KST)보다 뒤처지지 않게 맞춘다. days>0이면 시연용으로 그만큼 앞당긴다.
    → 날짜가 지정된 가상 개정 이벤트가 '그날 새벽'에 수집된다. 실제 모드에서는 아무것도 하지 않는다."""
    if not settings_service.get(conn, "sample_mode"):
        return None
    cur = settings_service.today(conn)
    new = max(cur, kst_today()) + timedelta(days=days)
    if new != cur:
        settings_service.set_value(conn, "sample_clock", new.isoformat(), actor)
        audit.log(conn, actor, "SETTING_CHANGE", "setting", "sample_clock",
                  {"before": cur.isoformat(), "after": new.isoformat(), "why": "자동 확인 날짜 맞춤" if not days else "다음 날 새벽 재현"})
    return new.isoformat()


def run_daily(conn, actor="system(자동 확인)", trigger="cron", advance_days=0):
    jid = conn.execute("INSERT INTO jobs(job_type, status, params, started_at) VALUES (?,?,?,?)",
                       (JOB_TYPE, "running", dumps({"trigger": trigger}), now_str())).lastrowid
    conn.commit()
    try:
        clock = _sync_sample_clock(conn, actor, advance_days)
        summary = tracker.collect(conn, actor, retries=RETRIES)
        summary["esrm_retried"] = esrm_service.retry_failed(conn)
        result = {"new_events": summary["new_events"], "transitions": len(summary["transitions"]),
                  "errors": summary["errors"], "esrm_retried": summary["esrm_retried"], "trigger": trigger,
                  "sample_clock": clock}
        conn.execute("UPDATE jobs SET status=?, result=?, finished_at=? WHERE id=?",
                     ("failed" if summary["errors"] else "done", dumps(result), now_str(), jid))
        conn.commit()
        return result
    except Exception as e:
        conn.rollback()
        conn.execute("UPDATE jobs SET status='failed', error=?, finished_at=? WHERE id=?", (str(e)[:500], now_str(), jid))
        conn.commit()
        raise


def status(conn):
    """기준 변경 소식 상단: 마지막 확인, 다음 확인 예정, 마지막 결과."""
    last = one(conn, "SELECT * FROM jobs WHERE job_type IN (?, 'collect') AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1",
               (JOB_TYPE,))
    last_auto = one(conn, "SELECT * FROM jobs WHERE job_type=? AND finished_at IS NOT NULL ORDER BY id DESC LIMIT 1", (JOB_TYPE,))
    manual = one(conn, "SELECT ts, actor FROM audit_logs WHERE action='SOURCE_COLLECT' ORDER BY id DESC LIMIT 1")
    now = now_dt()
    nxt = now.replace(hour=RUN_HOUR, minute=0, second=0, microsecond=0)
    if nxt <= now:
        nxt += timedelta(days=1)
    return {"last_check": manual["ts"] if manual else None, "last_by": manual["actor"] if manual else None,
            "last_auto": last_auto["finished_at"] if last_auto else None,
            "last_auto_status": last_auto["status"] if last_auto else None,
            "last_auto_result": loads(last_auto["result"], {}) if last_auto else {},
            "last_job": last, "next_check": nxt.strftime("%Y-%m-%d %H:%M"),
            "sample_mode": bool(settings_service.get(conn, "sample_mode"))}


# ── 로컬 실행용: 매일 06:00 이후 한 번 ─────────────────────────
_thread = None


def _already_ran_today(conn):
    today = now_dt().strftime("%Y-%m-%d")
    return one(conn, "SELECT 1 FROM jobs WHERE job_type=? AND started_at>=? LIMIT 1", (JOB_TYPE, today + " 00:00:00")) is not None


def start_local(db_path, interval=60):
    global _thread
    if _thread:
        return _thread

    def loop():
        while True:
            try:
                if datetime.now().hour >= RUN_HOUR:
                    conn = connect(db_path)
                    try:
                        if not _already_ran_today(conn):
                            run_daily(conn, trigger="local")
                    finally:
                        conn.close()
            except Exception:   # 다음 주기에 다시 시도(실패는 jobs에 남음)
                pass
            time.sleep(interval)

    _thread = threading.Thread(target=loop, name="daily-monitor", daemon=True)
    _thread.start()
    return _thread
