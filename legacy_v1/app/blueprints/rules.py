import json

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from app import current_actor
from app.db import get_db
from app.services import rule_service

bp = Blueprint("rules", __name__)


@bp.route("/rules")
def index():
    conn = get_db()
    f = request.args
    rows = rule_service.list_rules(conn, f.get("year") or None, f.get("status") or None, f.get("sample"))
    years = [r[0] for r in conn.execute("SELECT DISTINCT tax_year FROM rules ORDER BY tax_year DESC")]
    pending = conn.execute("SELECT * FROM rules WHERE status='pending_approval' ORDER BY id").fetchall()
    return render_template("rules.html", rows=rows, years=years, filters=f, pending=pending)


@bp.route("/rules/<rule_id>", methods=["GET", "POST"])
def detail(rule_id):
    conn = get_db()
    year = request.args.get("year", type=int)
    current = rule_service.get_current(conn, rule_id, year) or rule_service.get_latest(conn, rule_id)
    if not current:
        abort(404)
    form = None
    if request.method == "POST":
        f = request.form
        form = f
        try:
            formula = json.loads(f.get("formula") or "{}")
            target = json.loads(f.get("target_condition") or "{}")
            keywords = [k.strip() for k in (f.get("keywords") or "").split(",") if k.strip()]
            verified = bool(f.get("verified"))
            if verified and not (f.get("source_url") or "").strip():
                raise ValueError("검증 완료 처리에는 근거 출처 URL이 필요합니다.")
            fields = {
                "item_name": f.get("item_name", "").strip(), "formula": formula, "target_condition": target,
                "tax_year": int(f.get("tax_year")), "effective_date": f.get("effective_date") or None,
                "source_ref": f.get("source_ref") or None, "source_url": f.get("source_url") or None,
                "apply_mode": f.get("apply_mode"), "needs_interpretation": 1 if f.get("needs_interpretation") else 0,
                "keywords": keywords, "is_sample": 0 if verified else (1 if f.get("is_sample") else 0),
            }
            new = rule_service.create_version(conn, rule_id, fields, current_actor(), origin="manual_edit",
                                              change_note=f.get("change_note") or "관리 화면 수정",
                                              approver=current_actor(), verified=verified)
            flash(f"{rule_id} v{new['version']}을(를) 새 버전으로 저장했습니다(이전 버전은 이력에 보존).", "ok")
            return redirect(url_for("rules.detail", rule_id=rule_id, year=new["tax_year"]))
        except json.JSONDecodeError as e:
            flash(f"JSON 형식 오류: {e}", "error")
        except (ValueError, TypeError) as e:
            flash(f"저장 실패: {e}", "error")
    versions = rule_service.list_versions(conn, rule_id)
    return render_template("rule_detail.html", r=current, versions=versions, form=form, formula_types=rule_service.FORMULA_TYPES)


@bp.route("/rules/<rule_id>/versions")
def versions(rule_id):
    conn = get_db()
    vs = rule_service.list_versions(conn, rule_id)
    if not vs:
        abort(404)
    diffs = []
    for i, v in enumerate(vs):
        prev = vs[i + 1] if i + 1 < len(vs) else None
        diffs.append(rule_service.diff_versions(prev, v) if prev else [])
    return render_template("rule_versions.html", rule_id=rule_id, versions=list(zip(vs, diffs)))


@bp.route("/rules/<rule_id>/rollback/<int:version>", methods=["POST"])
def rollback(rule_id, version):
    try:
        new = rule_service.rollback(get_db(), rule_id, version, current_actor())
        flash(f"v{version} 내용으로 롤백해 v{new['version']}을(를) 만들었습니다.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("rules.versions", rule_id=rule_id))


@bp.route("/rules/pending/<int:row_id>/<action>", methods=["POST"])
def pending_action(row_id, action):
    conn = get_db()
    try:
        if action == "approve":
            r = rule_service.approve_pending(conn, row_id, current_actor())
            conn.execute("UPDATE source_items SET apply_state='applied' WHERE id=? AND apply_state='pending_approval' AND NOT EXISTS "
                         "(SELECT 1 FROM rules WHERE origin='monitor' AND origin_ref=? AND status='pending_approval')",
                         (r["origin_ref"], r["origin_ref"]))
            conn.commit()
            flash(f"{r['rule_id']} v{r['version']} 반영을 승인했습니다.", "ok")
        elif action == "reject":
            rule_service.reject_pending(conn, row_id, current_actor())
            flash("반영을 반려했습니다.", "ok")
        else:
            abort(404)
    except ValueError as e:
        flash(str(e), "error")
    return redirect(request.referrer or url_for("rules.index"))
