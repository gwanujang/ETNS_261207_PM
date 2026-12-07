"""Flask 앱 팩토리."""
import json
import os
import secrets
from pathlib import Path

from flask import Flask, abort, request, session

from app import db as dbm
from app.services import privacy, settings_service
from config.settings import (DATA_DIR, DB_PATH, DISCLAIMER, MAX_UPLOAD_BYTES, SEED_SOURCES_PATH, UPLOAD_DIR)


def _secret_key() -> str:
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    p = DATA_DIR / ".secret_key"
    if not p.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        p.write_text(secrets.token_hex(32), encoding="utf-8")
    return p.read_text(encoding="utf-8").strip()


def seed_sources(conn):
    if conn.execute("SELECT COUNT(*) FROM sources").fetchone()[0]:
        return 0
    items = json.loads(Path(SEED_SOURCES_PATH).read_text(encoding="utf-8"))
    ts = dbm.now_str()
    for s in items:
        conn.execute(
            "INSERT INTO sources(name, category, trust_grade, url, collector_type, parse_config, enabled, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,1,?,?)",
            (s["name"], s["category"], s["trust_grade"], s["url"], s["collector_type"], dbm.dumps(s.get("parse_config") or {}), ts, ts))
    conn.commit()
    return len(items)


def init_database(db_path, demo=False):
    from app.services import rule_service
    conn = dbm.connect(db_path)
    try:
        dbm.init_schema(conn)
        rule_service.seed(conn, demo=demo)
        seed_sources(conn)
    finally:
        conn.close()


def create_app(test_config: dict = None) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=_secret_key(),
        DB_PATH=Path(DB_PATH),
        UPLOAD_DIR=Path(UPLOAD_DIR),
        MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
        START_SCHEDULER=True,
        WTF_CSRF=True,
    )
    if test_config:
        app.config.update(test_config)
    app.config["UPLOAD_DIR"].mkdir(parents=True, exist_ok=True)
    init_database(app.config["DB_PATH"], demo=app.config.get("DEMO_SEED", False))
    app.teardown_appcontext(dbm.close_db)

    def csrf_token():
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_hex(16)
        return session["_csrf"]

    @app.before_request
    def check_csrf():
        if request.method == "POST" and app.config.get("WTF_CSRF"):
            token = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
            if not token or token != session.get("_csrf"):
                abort(400, "CSRF 토큰이 유효하지 않습니다. 페이지를 새로고침하세요.")

    @app.context_processor
    def inject():
        from app.services.monitor.classifier import STAGE_LABEL
        from app.services.review.explain import CONF_LABEL, STATUS_LABEL, TYPE_LABEL
        s = settings_service.get_all(dbm.get_db())
        return {"DISCLAIMER": DISCLAIMER, "csrf_token": csrf_token, "STAGE_LABEL": STAGE_LABEL,
                "TYPE_LABEL": TYPE_LABEL, "CONF_LABEL": CONF_LABEL, "STATUS_LABEL": STATUS_LABEL,
                "app_settings": s}

    @app.template_filter("mask")
    def _mask(v):
        return privacy.mask_text(v)

    @app.template_filter("won")
    def _won(v):
        try:
            return f"{int(v):,}"
        except (TypeError, ValueError):
            return "-" if v is None else v

    @app.template_filter("pretty_json")
    def _pretty(v):
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except ValueError:
                return v
        return json.dumps(v, ensure_ascii=False, indent=2, sort_keys=True)

    from app.blueprints import audit, briefing, dashboard, reviews, rules, settings
    for bp in (dashboard.bp, briefing.bp, reviews.bp, rules.bp, settings.bp, audit.bp):
        app.register_blueprint(bp)

    @app.errorhandler(413)
    def too_large(_e):
        from flask import flash, redirect, url_for
        flash(f"파일이 너무 큽니다(최대 {MAX_UPLOAD_BYTES // 1024 // 1024}MB).", "error")
        return redirect(url_for("reviews.index"))

    if app.config.get("START_SCHEDULER"):
        from app.services.monitor import scheduler
        scheduler.start(app.config["DB_PATH"])
    return app


def current_actor() -> str:
    return settings_service.get(dbm.get_db(), "operator_name") or "담당자"
