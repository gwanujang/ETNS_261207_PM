"""리플레이 모드(읽기 전용)."""
from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for

from app.db import get_db
from app.services import replay, settings_service

bp = Blueprint("replay", __name__, url_prefix="/replay")


@bp.before_request
def presentation_only():
    """리플레이는 관리 > 설정의 '발표 모드'가 켜져 있을 때만."""
    if not settings_service.get(get_db(), "presentation_mode"):
        if request.path.startswith("/replay/events") or request.path.startswith("/replay/as-of"):
            return jsonify({"ok": False, "error": "발표 모드가 꺼져 있습니다"}), 403
        flash("리플레이는 관리 > 설정에서 '발표 모드'를 켠 뒤 사용할 수 있습니다.", "error")
        return redirect(url_for("work.start"))
    return None


@bp.route("/")
def page():
    conn = get_db()
    today = settings_service.today(conn).isoformat()
    return render_template("replay.html", date_from=request.args.get("from", "2024-01-01"), date_to=request.args.get("to", today))


@bp.route("/events")
def events():
    conn = get_db()
    return jsonify(replay.events(conn, request.args.get("from", "2000-01-01"), request.args.get("to", "2999-12-31")))


@bp.route("/as-of")
def as_of():
    conn = get_db()
    return jsonify(replay.as_of(conn, request.args.get("date", settings_service.today(conn).isoformat())))
