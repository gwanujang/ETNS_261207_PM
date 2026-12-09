"""대시보드·알림 센터·설정·감사 로그."""
import csv
import io

from flask import Blueprint, Response, flash, g, redirect, render_template, request, url_for

from app.blueprints.auth import actor, admin_required
from app.db import get_db, loads, rows
from app.services import audit, issues, notify, settings_service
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


@bp.route("/notifications/read", methods=["POST"])
def notifications_read():
    conn = get_db()
    nid = request.form.get("id")
    notify.mark_read(conn, g.user, int(nid) if nid else None)
    conn.commit()
    target = request.form.get("next")
    return redirect(target if target and target.startswith("/") and not target.startswith("//") else url_for("main.notifications"))


SETTING_FIELDS = {
    "collect_time": "str", "tracked_laws": "lines", "notify_stages": "multi", "auto_apply_enabled": "bool",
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
        from app import scheduler
        scheduler.reschedule(conn)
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
