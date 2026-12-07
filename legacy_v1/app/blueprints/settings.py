import json
import re

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for

from app import current_actor
from app.db import get_db
from app.services import settings_service
from app.services.llm import available
from app.services.monitor import scheduler

bp = Blueprint("settings", __name__)


@bp.route("/settings", methods=["GET", "POST"])
def index():
    conn = get_db()
    if request.method == "POST":
        f = request.form
        errors = []
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", f.get("briefing_time", "")):
            errors.append("브리핑 시각은 HH:MM 형식이어야 합니다.")
        for k in ("amount_threshold", "recent_rule_days"):
            if not (f.get(k) or "").isdigit():
                errors.append(f"{k}는 0 이상의 정수여야 합니다.")
        for k in ("anomaly_yoy_ratio", "anomaly_z"):
            try:
                float(f.get(k))
            except (TypeError, ValueError):
                errors.append(f"{k}는 숫자여야 합니다.")
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("settings.index"))
        scope = [t for t in f.getlist("auto_scope") if t in settings_service.CHECK_TYPES]
        updates = {
            "fix_mode": "auto" if f.get("fix_mode") == "auto" else "confirm",
            "auto_scope": json.dumps(scope),
            "amount_threshold": f.get("amount_threshold"),
            "recent_rule_days": f.get("recent_rule_days"),
            "briefing_time": f.get("briefing_time"),
            "rule_apply_mode": "admin_approval" if f.get("rule_apply_mode") == "admin_approval" else "auto_notify",
            "sample_mode": "1" if f.get("sample_mode") else "0",
            "llm_enabled": "1" if f.get("llm_enabled") else "0",
            "operator_name": (f.get("operator_name") or "담당자").strip()[:30],
            "anomaly_yoy_ratio": f.get("anomaly_yoy_ratio"),
            "anomaly_z": f.get("anomaly_z"),
        }
        changed = settings_service.save(conn, updates, current_actor())
        if "briefing_time" in changed:
            scheduler.reschedule(current_app.config["DB_PATH"])
        flash(f"설정을 저장했습니다({len(changed)}개 변경).", "ok")
        return redirect(url_for("settings.index"))
    s = settings_service.typed(conn)
    return render_template("settings.html", s=s, check_types=settings_service.CHECK_TYPES,
                           next_run=scheduler.next_run(), llm_ready=available(True))
