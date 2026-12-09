"""대시보드·알림 센터·설정·감사 로그."""
import csv
import io
import os

from flask import Blueprint, Response, flash, g, jsonify, redirect, render_template, request, url_for

from app.blueprints.auth import actor, admin_required
import secrets

from werkzeug.security import generate_password_hash

from app.db import get_db, loads, now_str, one, rows
from app.services import access, audit, issues, notify, settings_service
from config.settings import STAGES

bp = Blueprint("main", __name__)


@bp.route("/")
def dashboard():
    """v2.1: 대시보드 대신 작업 시작 화면."""
    return redirect(url_for("work.start"))


@bp.route("/guide")
def guide():
    return redirect(url_for("work.start"))


@bp.route("/notifications")
def notifications():
    conn = get_db()
    kind = request.args.get("kind") or None
    unread = request.args.get("unread") == "1"
    items = notify.list_for(conn, g.user, kind=kind, unread_only=unread)
    return render_template("notifications.html", items=items, kind=kind, unread=unread)


@bp.route("/notifications/dismiss-toasts", methods=["POST"])
def notifications_dismiss_toasts():
    """우측 하단 [기준] 패널의 새 소식·새 자동 반영 [확인]: 표시만 지운다. 알림은 '안 읽음'으로 DB에 남는다."""
    conn = get_db()
    pref = notify.AUTO_PREF if request.form.get("kind") == "auto_applied" else None
    notify.dismiss_toasts(conn, g.user, int(request.form.get("upto") or 0), pref)
    conn.commit()
    return jsonify({"ok": True})


@bp.route("/notifications/read", methods=["POST"])
def notifications_read():
    conn = get_db()
    nid = request.form.get("id")
    notify.mark_read(conn, g.user, int(nid) if nid else None)
    conn.commit()
    target = request.form.get("next")
    return redirect(target if target and target.startswith("/") and not target.startswith("//") else url_for("main.notifications"))


SETTING_FIELDS = {
    "tracked_laws": "lines", "notify_stages": "multi", "auto_apply_enabled": "bool", "approval_required": "bool",
    "fix_mode": "str", "auto_fix_rules": "multi", "auto_fix_amount_threshold": "int", "auto_fix_min_confidence": "float",
    "recent_rule_protect_days": "int", "reinspect_window_days": "int", "llm_enabled": "bool", "llm_model": "str",
    "sample_mode": "bool", "sample_clock": "str", "esrm_adapter": "str", "presentation_mode": "bool",
}


@bp.route("/settings", methods=["GET", "POST"])
@admin_required
def settings():
    conn = get_db()
    if request.method == "POST":
        before = settings_service.get_all(conn)
        for key, kind in SETTING_FIELDS.items():
            if kind == "bool":
                val = request.form.get(key) == "1"
            elif kind == "multi":
                val = request.form.getlist(key)
            elif kind == "lines":
                val = [x.strip() for x in request.form.get(key, "").splitlines() if x.strip()]
            elif kind == "int":
                try:
                    val = int(request.form.get(key, before[key]))
                except ValueError:
                    flash(f"{key}: 정수를 입력하세요.", "error")
                    return redirect(url_for("main.settings"))
            elif kind == "float":
                try:
                    val = float(request.form.get(key, before[key]))
                except ValueError:
                    flash(f"{key}: 숫자를 입력하세요.", "error")
                    return redirect(url_for("main.settings"))
            else:
                val = request.form.get(key, before[key]).strip()
            if val != before.get(key):
                settings_service.set_value(conn, key, val, actor())
                audit.log(conn, actor(), "SETTING_CHANGE", "setting", key, {"before": before.get(key), "after": val})
        _save_rule_owners(conn, before.get("rule_owners") or {})
        conn.commit()
        flash("설정을 저장했습니다.", "ok")
        return redirect(url_for("main.settings"))
    rules = rows(conn, "SELECT rule_id, name, auto_fixable FROM rules ORDER BY rule_id")
    from app.services import demo
    owners = {r["rule_id"]: issues.default_owner(conn, r["rule_id"]) for r in rules}
    return render_template("settings.html", s=settings_service.get_all(conn), rules=rules, stages=STAGES + ["closed"],
                           demo_state=demo.amendment_state(conn), owners=owners, owner_labels=issues.owner_labels())


def _save_rule_owners(conn, before):
    """룰별 기본 처리 주체: 기본값(config/rule_owners.json)과 다른 것만 설정에 남긴다. 열린 이슈는 다음 검사 때 따라 바뀐다
    (카드에서 직접 바꾼 이슈는 그대로)."""
    cfg = issues.cfg()
    after = {}
    for r in rows(conn, "SELECT rule_id FROM rules"):
        v = request.form.get(f"owner_{r['rule_id']}")
        if v is None:
            return                                   # 이 항목이 없는 폼(예전 화면)은 건드리지 않음
        base = cfg["rules"].get(r["rule_id"], {}).get("owner") or cfg["default_owner"]
        if v in cfg["owners"] and v != base:
            after[r["rule_id"]] = v
    if after != before:
        settings_service.set_value(conn, "rule_owners", after, actor())
        audit.log(conn, actor(), "SETTING_CHANGE", "setting", "rule_owners", {"before": before, "after": after})


@bp.route("/settings/demo-reset", methods=["POST"])
@admin_required
def demo_reset():
    """시연용 가상 개정을 수집 전 상태로(반영됐으면 정식 롤백). 샘플 모드에서만."""
    from app.services import demo
    conn = get_db()
    if not settings_service.get(conn, "sample_mode"):
        flash("샘플 모드에서만 시연 초기화를 쓸 수 있습니다.", "error")
        return redirect(url_for("main.settings"))
    try:
        done = demo.reset_amendment(conn, actor())
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        flash(f"초기화 실패: {e}", "error")
        return redirect(url_for("main.settings"))
    conn.commit()
    flash("시연 초기화 완료: " + (" · ".join(done) if done else "이미 처음 상태입니다.") + " → [기준 변경 소식]에서 [지금 수집]을 누르면 다시 시작됩니다.", "ok")
    return redirect(url_for("main.settings"))


@bp.route("/settings/fix-mode", methods=["POST"])
def fix_mode():
    """담당자도 자동 수정 켜기/끄기 가능(FR-F4)."""
    conn = get_db()
    mode = "auto" if request.form.get("fix_mode") == "auto" else "confirm"
    before = settings_service.get(conn, "fix_mode")
    if mode != before:
        settings_service.set_value(conn, "fix_mode", mode, actor())
        audit.log(conn, actor(), "SETTING_CHANGE", "setting", "fix_mode", {"before": before, "after": mode})
        conn.commit()
    flash("자동 수정을 켰습니다. 안전 조건을 만족하는 오류만 즉시 수정됩니다." if mode == "auto" else "확인 후 수정 모드입니다.", "ok")
    nxt = request.form.get("next") or url_for("work.start")
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("work.start"))


def _audit_query(conn):
    sql, args = "SELECT * FROM audit_logs WHERE 1=1", []
    for field, col in (("action", "action"), ("target_type", "target_type"), ("actor", "actor")):
        if request.args.get(field):
            sql += f" AND {col}=?"
            args.append(request.args[field])
    if request.args.get("from"):
        sql += " AND ts>=?"
        args.append(request.args["from"])
    if request.args.get("to"):
        sql += " AND ts<=?"
        args.append(request.args["to"] + " 23:59:59")
    return rows(conn, sql + " ORDER BY id DESC LIMIT 1000", args)


# ── 시연 샘플(관리자): 급한 순서를 고루 보여 주는 가상 문서 추가 ─────────
@bp.route("/admin/demo-samples", methods=["GET", "POST"])
@admin_required
def demo_samples_page():
    from app.services import demo_samples
    conn = get_db()
    steps = demo_samples.plan(conn)
    if request.method == "POST":
        if not steps:
            flash("넣을 샘플이 없습니다(이미 모두 있음).", "ok")
            return redirect(url_for("main.demo_samples_page"))
        log = demo_samples.apply(conn, steps)
        audit.log(conn, actor(), "DEMO_SAMPLES_LOAD", "system", "demo_samples", {"steps": demo_samples.describe(steps), "result": log})
        conn.commit()
        flash("시연 샘플을 넣었습니다: " + " / ".join(log), "ok")
        return redirect(url_for("work.start"))
    return render_template("demo_samples.html", steps=demo_samples.describe(steps))


# ── 사용자·고객사 배정(관리자) ─────────────────────────────
@bp.route("/users")
@admin_required
def users():
    conn = get_db()
    us = rows(conn, "SELECT id, username, display_name, role, must_change_pw, disabled_at, created_at FROM users ORDER BY id")
    assigned = {}
    for r in rows(conn, "SELECT user_id, client_code FROM user_clients"):
        assigned.setdefault(r["user_id"], set()).add(r["client_code"])
    clients = access.all_clients(conn)
    by_client = {c: [u["display_name"] for u in us if u["role"] == "operator" and not u["disabled_at"]
                     and c in assigned.get(u["id"], set())] for c in clients}
    return render_template("users.html", users=us, assigned=assigned, clients=clients, by_client=by_client)


def _temp_password():
    return secrets.token_urlsafe(6)


def _active_admins(conn, excluding=None):
    return conn.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND disabled_at IS NULL AND id<>?",
                        (excluding or 0,)).fetchone()[0]


@bp.route("/users/new", methods=["POST"])
@admin_required
def user_new():
    conn = get_db()
    username = (request.form.get("username") or "").strip()
    name = (request.form.get("display_name") or "").strip()
    role = request.form.get("role") if request.form.get("role") in ("operator", "admin") else "operator"
    if not username or not name or not username.replace("_", "").replace(".", "").isalnum() or len(username) > 40:
        flash("아이디(영문·숫자)와 이름을 입력하세요.", "error")
        return redirect(url_for("main.users"))
    if one(conn, "SELECT 1 FROM users WHERE username=?", (username,)):
        flash("이미 있는 아이디입니다.", "error")
        return redirect(url_for("main.users"))
    pw = _temp_password()
    cur = conn.execute("INSERT INTO users(username, display_name, password_hash, role, must_change_pw, created_at) "
                       "VALUES (?,?,?,?,1,?)", (username, name, generate_password_hash(pw), role, now_str()))
    uid = cur.lastrowid
    access.set_clients(conn, uid, request.form.getlist("clients"), actor())
    audit.log(conn, actor(), "USER_CREATE", "user", username, {"role": role})
    conn.commit()
    flash(f"'{name}' 계정을 만들었습니다. 임시 비밀번호: {pw} (첫 로그인 때 바꾸게 됩니다. 이 화면을 벗어나면 다시 볼 수 없습니다)", "ok")
    return redirect(url_for("main.users"))


@bp.route("/users/<int:uid>", methods=["POST"])
@admin_required
def user_update(uid):
    conn = get_db()
    u = one(conn, "SELECT * FROM users WHERE id=?", (uid,))
    if not u:
        return redirect(url_for("main.users"))
    act = request.form.get("act")
    me = uid == g.user["id"]
    if act == "save":
        role = request.form.get("role") if request.form.get("role") in ("operator", "admin") else u["role"]
        if role != u["role"]:
            if u["role"] == "admin" and (me or not _active_admins(conn, uid)):
                flash("자기 자신이나 마지막 관리자의 권한은 낮출 수 없습니다.", "error")
                return redirect(url_for("main.users"))
            conn.execute("UPDATE users SET role=? WHERE id=?", (role, uid))
            audit.log(conn, actor(), "USER_ROLE", "user", u["username"], {"from": u["role"], "to": role})
        access.set_clients(conn, uid, request.form.getlist("clients"), actor())
        flash(f"'{u['display_name']}' 설정을 저장했습니다.", "ok")
    elif act in ("disable", "enable"):
        if act == "disable" and (me or (u["role"] == "admin" and not _active_admins(conn, uid))):
            flash("자기 자신이나 마지막 관리자는 사용 중지할 수 없습니다.", "error")
            return redirect(url_for("main.users"))
        conn.execute("UPDATE users SET disabled_at=? WHERE id=?", (now_str() if act == "disable" else None, uid))
        audit.log(conn, actor(), "USER_DISABLE" if act == "disable" else "USER_ENABLE", "user", u["username"])
        flash(f"'{u['display_name']}' 계정을 {'사용 중지' if act == 'disable' else '다시 사용'}합니다.", "ok")
    elif act == "reset":
        pw = _temp_password()
        conn.execute("UPDATE users SET password_hash=?, must_change_pw=1 WHERE id=?", (generate_password_hash(pw), uid))
        audit.log(conn, actor(), "USER_PW_RESET", "user", u["username"])
        flash(f"'{u['display_name']}' 임시 비밀번호: {pw} (첫 로그인 때 바꾸게 됩니다)", "ok")
    conn.commit()
    return redirect(url_for("main.users"))


# ── 매일 자동 확인(Vercel Cron) ─────────────────────────────
@bp.route("/api/cron/daily")
def cron_daily():
    """Vercel Cron이 매일 06:00(KST) 부른다. Authorization: Bearer <CRON_SECRET> 이 맞을 때만 실행(로그인 없음)."""
    secret = os.environ.get("CRON_SECRET", "")
    if not secret or request.headers.get("Authorization", "") != f"Bearer {secret}":
        return jsonify({"ok": False, "error": "forbidden"}), 403
    from app.services import monitor
    result = monitor.run_daily(get_db(), trigger="cron")
    return jsonify({"ok": not result["errors"], **result})


@bp.route("/audit")
@admin_required
def audit_logs():
    conn = get_db()
    actions = [r["action"] for r in rows(conn, "SELECT DISTINCT action FROM audit_logs ORDER BY action")]
    return render_template("audit.html", logs=_audit_query(conn), actions=actions, q=request.args)


@bp.route("/audit.csv")
@admin_required
def audit_csv():
    conn = get_db()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "ts", "actor", "action", "target_type", "target_id", "result", "detail"])
    for r in _audit_query(conn):
        w.writerow([r["id"], r["ts"], r["actor"], r["action"], r["target_type"], r["target_id"], r["result"], r["detail"]])
    audit.log(conn, actor(), "REPORT_DOWNLOAD", "audit", "csv", commit=True)
    return Response("﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=audit_logs.csv"})
