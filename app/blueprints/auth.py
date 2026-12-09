"""로그인·역할 기반 접근 제어(로컬 계정)."""
from functools import wraps

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from app.db import get_db, one
from app.services import audit

bp = Blueprint("auth", __name__)

PUBLIC = {"auth.login", "static", "main.cron_daily"}   # cron은 CRON_SECRET으로 따로 막는다


def load_user():
    g.user = None
    uid = session.get("uid")
    if uid:
        g.user = one(get_db(), "SELECT id, username, display_name, role, must_change_pw FROM users "
                               "WHERE id=? AND disabled_at IS NULL", (uid,))
    if request.endpoint in PUBLIC or request.endpoint is None:
        return None
    if g.user is None:
        return redirect(url_for("auth.login", next=request.full_path))
    if g.user["must_change_pw"] and request.endpoint not in ("auth.change_password", "auth.logout"):
        return redirect(url_for("auth.change_password"))
    return None


def decide_required(fn):
    """결정(예외 처리·마감 해제·기준 확인) 권한: 내부 결재를 끄면 담당자 누구나, 켜면 운영 권한자만."""
    @wraps(fn)
    def wrapper(*a, **kw):
        from app.db import get_db
        from app.services import access
        if not g.user or not access.can_decide(get_db(), g.user):
            abort(403)
        return fn(*a, **kw)
    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not g.user or g.user["role"] != "admin":
            abort(403, "관리자만 할 수 있습니다.")
        return fn(*a, **kw)
    return wrapper


def actor():
    return g.user["display_name"] if g.get("user") else "system"


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        conn = get_db()
        u = one(conn, "SELECT * FROM users WHERE username=?", (request.form.get("username", "").strip(),))
        if u and not u["disabled_at"] and check_password_hash(u["password_hash"], request.form.get("password", "")):
            session.clear()
            session["uid"] = u["id"]
            audit.log(conn, u["display_name"], "LOGIN", "user", u["username"], commit=True)
            nxt = request.args.get("next") or ""
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("work.start"))
        audit.log(conn, "anonymous", "LOGIN_FAIL", "user", request.form.get("username", "")[:40], result="error", commit=True)
        flash("아이디 또는 비밀번호가 올바르지 않습니다.", "error")
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/password", methods=["GET", "POST"])
def change_password():
    if request.method == "POST":
        conn = get_db()
        u = one(conn, "SELECT * FROM users WHERE id=?", (g.user["id"],))
        new, new2 = request.form.get("new", ""), request.form.get("new2", "")
        if not check_password_hash(u["password_hash"], request.form.get("current", "")):
            flash("현재 비밀번호가 올바르지 않습니다.", "error")
        elif len(new) < 4 or new != new2:
            flash("새 비밀번호는 4자 이상이고 두 번 같게 입력해야 합니다.", "error")
        else:
            conn.execute("UPDATE users SET password_hash=?, must_change_pw=0 WHERE id=?", (generate_password_hash(new), u["id"]))
            audit.log(conn, u["display_name"], "PASSWORD_CHANGE", "user", u["username"])
            conn.commit()
            flash("비밀번호를 변경했습니다.", "ok")
            return redirect(url_for("work.start"))
    return render_template("password.html")
