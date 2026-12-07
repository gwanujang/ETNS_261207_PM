import json
from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from app import current_actor
from app.db import dumps, get_db, loads, now_str
from app.services import audit_service, settings_service
from app.services.monitor import applier, pipeline

bp = Blueprint("briefing", __name__)


@bp.route("/briefing")
@bp.route("/briefing/<day>")
def index(day=None):
    conn = get_db()
    day = day or date.today().isoformat()
    b = pipeline.get_briefing(conn, day)
    days = [r["briefing_date"] for r in conn.execute("SELECT briefing_date FROM briefings ORDER BY briefing_date DESC LIMIT 30")]
    pending_rules = conn.execute("SELECT * FROM rules WHERE status='pending_approval' ORDER BY id").fetchall()
    return render_template("briefing.html", b=b, day=day, days=days, pending_rules=pending_rules,
                           settings=settings_service.typed(conn))


@bp.route("/briefing/run", methods=["POST"])
def run_now():
    conn = get_db()
    stats = pipeline.run_monitor(conn, actor=current_actor())
    b = stats["briefing"]
    msg = f"수집 완료: 출처 {stats['sources']}곳, 항목 {stats['items']}건 / 확정 {b['confirmed']} · 후보 {b['candidate']} · 감지 {b['detected']}"
    flash(msg, "ok")
    for e in stats["errors"]:
        flash(f"[{e['source']}] 수집 실패: {e['error']} — 샘플 데이터 모드 또는 수동 등록을 이용하세요.", "error")
    return redirect(url_for("briefing.index"))


@bp.route("/briefing/items/<int:item_id>")
def item_detail(item_id):
    conn = get_db()
    it = conn.execute("SELECT i.*, s.name AS source_name, s.category, s.trust_grade FROM source_items i "
                      "JOIN sources s ON s.id=i.source_id WHERE i.id=?", (item_id,)).fetchone()
    if not it:
        abort(404)
    hist = conn.execute("SELECT * FROM item_stage_history WHERE item_id=? ORDER BY id", (item_id,)).fetchall()
    impacts = conn.execute("SELECT * FROM item_impacts WHERE item_id=? ORDER BY rule_id", (item_id,)).fetchall()
    return render_template("item_detail.html", it=it, hist=hist, impacts=impacts,
                           proposed=loads(it["proposed_changes"], []))


@bp.route("/briefing/items/<int:item_id>/approve", methods=["POST"])
def approve(item_id):
    n = applier.approve_item(get_db(), item_id, current_actor())
    flash(f"룰 반영을 승인했습니다({n}건 활성화).", "ok")
    return redirect(request.referrer or url_for("briefing.index"))


@bp.route("/briefing/items/<int:item_id>/reject", methods=["POST"])
def reject(item_id):
    applier.reject_item(get_db(), item_id, current_actor())
    flash("룰 반영을 반려했습니다.", "ok")
    return redirect(request.referrer or url_for("briefing.index"))


@bp.route("/briefing/items/<int:item_id>/values", methods=["POST"])
def set_values(item_id):
    conn = get_db()
    try:
        changes = json.loads(request.form.get("proposed_changes") or "[]")
        if isinstance(changes, dict):
            changes = [changes]
        state = applier.set_values(conn, item_id, changes, current_actor(), settings_service.typed(conn)["rule_apply_mode"])
        flash(f"변경값을 입력했습니다. 반영 상태: {state}", "ok")
    except (ValueError, json.JSONDecodeError) as e:
        flash(f"입력 오류: {e}", "error")
    return redirect(url_for("briefing.item_detail", item_id=item_id))


@bp.route("/briefing/manual", methods=["GET", "POST"])
def manual():
    conn = get_db()
    sources = conn.execute("SELECT * FROM sources ORDER BY category, name").fetchall()
    if request.method == "POST":
        f = request.form
        src = conn.execute("SELECT * FROM sources WHERE id=?", (f.get("source_id", type=int),)).fetchone()
        if not src or not f.get("title"):
            flash("출처와 제목은 필수입니다.", "error")
            return render_template("manual.html", sources=sources, form=f)
        proposed = None
        if (f.get("proposed_changes") or "").strip():
            try:
                proposed = json.loads(f["proposed_changes"])
                if isinstance(proposed, dict):
                    proposed = [proposed]
            except json.JSONDecodeError as e:
                flash(f"구조화 변경값 JSON 오류: {e}", "error")
                return render_template("manual.html", sources=sources, form=f)
        raw = {"title": f["title"], "url": f.get("url") or None, "content": f.get("content", ""),
               "published_at": f.get("published_at") or date.today().isoformat(),
               "promulgation_date": f.get("promulgation_date") or None, "effective_date": f.get("effective_date") or None,
               "tax_year": f.get("tax_year", type=int), "proposed_changes": proposed}
        sdict = dict(src)
        sdict["parse_config"] = loads(sdict.get("parse_config"), {})
        item_id = pipeline.ingest_item(conn, sdict, raw, settings_service.typed(conn), date.today(), current_actor())
        audit_service.log(conn, current_actor(), "ITEM_MANUAL_REGISTER", "source_item", item_id, {"title": f["title"]})
        pipeline.build_briefing(conn, date.today())
        flash("수동 등록 완료. 5단계 판정과 반영 규칙이 동일하게 적용되었습니다.", "ok")
        return redirect(url_for("briefing.item_detail", item_id=item_id))
    return render_template("manual.html", sources=sources, form={})


# ---------- 출처 관리 ----------
@bp.route("/sources")
def sources():
    rows = get_db().execute("SELECT * FROM sources ORDER BY category, trust_grade, name").fetchall()
    return render_template("sources.html", rows=rows)


@bp.route("/sources/new", methods=["GET", "POST"])
@bp.route("/sources/<int:sid>/edit", methods=["GET", "POST"])
def source_form(sid=None):
    conn = get_db()
    row = conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone() if sid else None
    if sid and not row:
        abort(404)
    if request.method == "POST":
        f = request.form
        try:
            pc = json.loads(f.get("parse_config") or "{}")
        except json.JSONDecodeError as e:
            flash(f"parse_config JSON 오류: {e}", "error")
            return render_template("source_form.html", row=f, sid=sid)
        cat = f.get("category") if f.get("category") in ("official", "secondary") else "secondary"
        grade = f.get("trust_grade") if f.get("trust_grade") in ("A", "B", "C") else "C"
        if cat == "secondary":
            grade = "C"  # 보조 출처는 C 등급 고정(확정 판정 불가)
        vals = (f.get("name", "").strip(), cat, grade, f.get("url", "").strip(), f.get("collector_type", "manual"),
                dumps(pc), 1 if f.get("enabled") else 0, now_str())
        if not vals[0]:
            flash("출처명은 필수입니다.", "error")
            return render_template("source_form.html", row=f, sid=sid)
        try:
            if sid:
                conn.execute("UPDATE sources SET name=?, category=?, trust_grade=?, url=?, collector_type=?, parse_config=?, "
                             "enabled=?, updated_at=? WHERE id=?", (*vals, sid))
                action = "SOURCE_UPDATE"
            else:
                cur = conn.execute("INSERT INTO sources(name, category, trust_grade, url, collector_type, parse_config, enabled, "
                                   "updated_at, created_at) VALUES (?,?,?,?,?,?,?,?,?)", (*vals, now_str()))
                sid = cur.lastrowid
                action = "SOURCE_CREATE"
            audit_service.log(conn, current_actor(), action, "source", sid, {"name": vals[0], "category": cat, "grade": grade},
                              commit=False)
            conn.commit()
        except Exception as e:
            conn.rollback()
            flash(f"저장 실패: {e}", "error")
            return render_template("source_form.html", row=f, sid=sid)
        flash("출처를 저장했습니다.", "ok")
        return redirect(url_for("briefing.sources"))
    return render_template("source_form.html", row=row, sid=sid)


@bp.route("/sources/<int:sid>/toggle", methods=["POST"])
def source_toggle(sid):
    conn = get_db()
    conn.execute("UPDATE sources SET enabled=1-enabled, updated_at=? WHERE id=?", (now_str(), sid))
    audit_service.log(conn, current_actor(), "SOURCE_TOGGLE", "source", sid, None)
    return redirect(url_for("briefing.sources"))
