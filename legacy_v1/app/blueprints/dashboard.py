from datetime import date

from flask import Blueprint, render_template

from app.db import get_db
from app.services.monitor import pipeline, scheduler

bp = Blueprint("dashboard", __name__)


@bp.route("/")
def index():
    conn = get_db()
    today = date.today().isoformat()
    briefing = pipeline.get_briefing(conn, today)
    last = conn.execute("SELECT briefing_date FROM briefings ORDER BY briefing_date DESC LIMIT 1").fetchone()
    runs = conn.execute("SELECT * FROM review_runs ORDER BY id DESC LIMIT 5").fetchall()
    pending = {
        "rule_approval": conn.execute("SELECT COUNT(*) FROM rules WHERE status='pending_approval'").fetchone()[0],
        "value_needed": conn.execute("SELECT COUNT(*) FROM source_items WHERE apply_state='pending_value'").fetchone()[0],
        "findings": conn.execute("SELECT COUNT(*) FROM review_findings f JOIN review_runs r ON r.id=f.run_id "
                                 "WHERE f.status='pending' AND f.suggested_value IS NOT NULL").fetchone()[0],
    }
    sample_rules = conn.execute("SELECT COUNT(*) FROM rules WHERE status='active' AND is_sample=1").fetchone()[0]
    auto_applied = conn.execute(
        "SELECT * FROM audit_logs WHERE action IN ('RULE_APPLY_AUTO','RULE_APPLY_APPROVED') ORDER BY id DESC LIMIT 5").fetchall()
    return render_template("dashboard.html", briefing=briefing, today=today, last=last, runs=runs, pending=pending,
                           sample_rules=sample_rules, auto_applied=auto_applied, next_run=scheduler.next_run())
