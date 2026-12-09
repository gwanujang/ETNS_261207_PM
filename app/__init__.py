"""Flask 앱 팩토리."""
import json
import os
import secrets
from pathlib import Path

from flask import Flask, abort, g, request, session

from app import db as dbm
from config.settings import RUNTIME_DATA_DIR as DATA_DIR, DB_PATH, DISCLAIMER, MAX_UPLOAD_BYTES, STAGE_LABEL


def _secret_key() -> str:
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    p = DATA_DIR / ".secret_key"
    if not p.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        p.write_text(secrets.token_hex(32), encoding="utf-8")
    return p.read_text(encoding="utf-8").strip()


def create_app(test_config: dict = None) -> Flask:
    app = Flask(__name__)
    app.config.update(SECRET_KEY=_secret_key(), DB_PATH=Path(DB_PATH), MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES + 1024 * 1024,
                      START_SCHEDULER=False, CSRF_ENABLED=True, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")
    if test_config:
        app.config.update(test_config)

    from app.seed import init_database
    init_database(app.config["DB_PATH"])
    app.teardown_appcontext(dbm.close_db)

    def csrf_token():
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_hex(16)
        return session["_csrf"]

    @app.before_request
    def check_csrf():
        if request.method == "POST" and app.config.get("CSRF_ENABLED"):
            token = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
            if not token or token != session.get("_csrf"):
                abort(400, "보안 토큰이 유효하지 않습니다. 페이지를 새로고침한 뒤 다시 시도하세요.")

    from app.blueprints import auth
    app.before_request(auth.load_user)

    @app.context_processor
    def inject():
        from app.services import access, notify, rule_brief, settings_service, todo
        from app.services.fixing.safety import REASON_LABEL
        from app.services.inspection.explainer import fmt_value
        user = g.get("user")
        conn = dbm.get_db()
        return {"DISCLAIMER": DISCLAIMER, "csrf_token": csrf_token, "STAGE_LABEL": STAGE_LABEL, "current_user": user,
                "unread_count": notify.unread_count(conn, user) if user else 0, "REASON_LABEL": REASON_LABEL,
                "fmt_value": fmt_value, "app_settings": settings_service.get_all(conn),
                "today": settings_service.today(conn).isoformat(), "is_demo_site": bool(os.environ.get("VERCEL")),
                "todo": todo.build(conn, user) if user else {"urgent": [], "next": [], "count": 0},
                "law_toasts": notify.toasts(conn, user),
                "can_decide": access.can_decide(conn, user), "approval_required": access.approval_required(conn),
                "rule_overview": rule_brief.overview(conn, user) if user else None,
                "auto_new": notify.toasts(conn, user, kind="auto_applied", pref=notify.AUTO_PREF) if user else {"items": []}}

    @app.template_filter("won")
    def _won(v):
        try:
            return f"{int(round(float(v))):,}"
        except (TypeError, ValueError):
            return "-" if v in (None, "") else v

    @app.template_filter("fromjson")
    def _fromjson(v):
        return dbm.loads(v, v)

    @app.template_filter("pretty")
    def _pretty(v):
        if isinstance(v, str):
            v = dbm.loads(v, v)
        if isinstance(v, (dict, list)):
            return json.dumps(v, ensure_ascii=False, sort_keys=True)
        return "" if v is None else v

    @app.template_filter("mask")
    def _mask(v):
        from app.services.privacy import mask_text
        return mask_text(v)

    from app.blueprints import amendments, esrm, inspections, main, proposals, replay, rules, work
    for bp in (auth.bp, main.bp, work.bp, amendments.bp, proposals.bp, rules.bp, replay.bp, inspections.bp, esrm.bp):
        app.register_blueprint(bp)

    @app.errorhandler(413)
    def too_large(_e):
        return f"파일이 너무 큽니다(최대 {MAX_UPLOAD_BYTES // 1024 // 1024}MB).", 413

    if app.config.get("START_SCHEDULER"):      # 로컬 run.py 전용. 운영(Vercel)은 vercel.json의 Cron이 부른다
        from app.services import monitor
        monitor.start_local(app.config["DB_PATH"])
    return app
