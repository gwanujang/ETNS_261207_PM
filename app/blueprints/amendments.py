"""개정 항목 추적 보드."""
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from app.blueprints.auth import actor, admin_required, decide_required
from app.db import get_db, loads, one, rows
from app.services import audit, impact, settings_service, tracker
from app.services.ruleset import proposals
from config.settings import STAGES, load_config

bp = Blueprint("amendments", __name__, url_prefix="/amendments")


@bp.route("/")
def board():
    """v2.1: 추적 보드는 '기준 변경 소식' 한 페이지로 통합."""
    return redirect(url_for("work.news"))


@bp.route("/collect", methods=["POST"])
def collect():
    conn = get_db()
    summary = tracker.collect(conn, actor())
    conn.commit()
    msg = f"수집 완료: 새 원천 이벤트 {summary['new_events']}건, 단계 변경 {len(summary['transitions'])}건"
    if summary["errors"]:
        msg += " · 오류: " + "; ".join(f"{k}: {v}" for k, v in summary["errors"].items())
    flash(msg, "error" if summary["errors"] else "ok")
    return redirect(url_for("work.news"))


@bp.route("/clock", methods=["POST"])
@admin_required
def advance_clock():
    """샘플 모드 시연용: 샘플 시계를 N일 앞당긴 뒤 '매일 새벽 자동 확인'과 똑같은 작업을 돌린다."""
    from app.services import monitor
    conn = get_db()
    if not settings_service.get(conn, "sample_mode"):
        abort(400, "샘플 모드에서만 사용할 수 있습니다.")
    days = max(1, min(30, int(request.form.get("days", 1))))
    r = monitor.run_daily(conn, trigger="sample_replay", advance_days=days)
    flash(f"{r['sample_clock']} 새벽 자동 확인 재현: 새 소식 {r['transitions']}건"
          + (" · 우측 아래 알림을 확인하세요." if r["transitions"] else ""), "ok")
    return redirect(url_for("work.news"))


@bp.route("/<int:item_id>")
def detail(item_id):
    conn = get_db()
    it = one(conn, "SELECT * FROM amendment_items WHERE id=?", (item_id,))
    if not it:
        abort(404)
    # 열람 기록(30분 중복 제외) + 이 항목의 단계 변경 알림은 읽음 처리(우측 하단 알림·'새 소식' 표시가 사라짐)
    audit.log_view(conn, actor(), "AMENDMENT_VIEW", "amendment_item", item_id, {"stage": it["stage"]})
    from app.services import notify
    for n in notify.list_for(conn, g.user, kind="stage_change", unread_only=True, limit=500):
        if n["item_id"] == item_id:
            notify.mark_read(conn, g.user, n["id"])
    conn.commit()
    history = rows(conn, "SELECT * FROM amendment_stage_history WHERE item_id=? ORDER BY id", (item_id,))
    for h in history:
        h["evidence_obj"] = loads(h["evidence"], {})
    links = rows(conn, "SELECT * FROM amendment_rule_links WHERE item_id=? ORDER BY rule_id, param_key", (item_id,))
    raws = rows(conn, "SELECT r.*, s.code FROM law_raw_events r JOIN law_sources s ON s.id=r.source_id WHERE r.item_id=? ORDER BY r.id", (item_id,))
    props = rows(conn, "SELECT * FROM rule_change_proposals WHERE item_id=? ORDER BY id DESC", (item_id,))
    param_keys = sorted({(r, k) for pairs in load_config("article_rule_map")["map"].values() for r, k in pairs})
    return render_template("amendment_detail.html", it=it, history=history, links=links, raws=raws, props=props,
                           old_new=loads(it["old_new"], []), articles=loads(it["articles"], []),
                           history_only=tracker.is_history_only(it), param_keys=param_keys,
                           sys=impact.system_status(conn, it), sources=impact.sources_for(conn, it),
                           analysis=impact.for_item(conn, it, g.user),
                           LEGAL_STEPS=impact.LEGAL_STEPS, SYSTEM_STEPS=impact.SYSTEM_STEPS)


@bp.route("/<int:item_id>/tax-year", methods=["POST"])
@decide_required
def confirm_tax_year(item_id):
    conn = get_db()
    try:
        ty = int(request.form["tax_year"])
    except (KeyError, ValueError):
        abort(400, "귀속연도를 입력하세요.")
    r = tracker.confirm_tax_year(conn, item_id, ty, actor())
    conn.commit()
    flash(f"적용 귀속연도 {ty} 확인" + (f" · 단계: {r[0]} → {r[1]}" if r else ""), "ok")
    return redirect(url_for("amendments.detail", item_id=item_id))


@bp.route("/<int:item_id>/link", methods=["POST"])
@decide_required
def add_link(item_id):
    conn = get_db()
    rid, key = request.form.get("param", "|").split("|", 1)
    tracker.add_link(conn, item_id, rid, key, actor())
    conn.commit()
    return redirect(url_for("amendments.detail", item_id=item_id))


@bp.route("/<int:item_id>/proposal", methods=["POST"])
@decide_required
def make_proposal(item_id):
    conn = get_db()
    try:
        pid = proposals.create_for_item(conn, item_id, actor())
    except proposals.ProposalError as e:
        flash(str(e), "error")
        return redirect(url_for("amendments.detail", item_id=item_id))
    conn.commit()
    if pid:
        return redirect(url_for("proposals.detail", pid=pid))
    flash("이미 변경안이 있습니다.", "error")
    return redirect(url_for("amendments.detail", item_id=item_id))
