"""룰 변경안 검토·승인(관리자)."""
import json

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from app.blueprints.auth import actor, decide_required
from app.db import get_db
from app.services.ruleset import proposals, versions

bp = Blueprint("proposals", __name__, url_prefix="/proposals")


@bp.before_request
def _admin_only():
    """변경안 확인: 내부 결재를 끄면(기본) 담당자 누구나, 켜면 운영 권한자만."""
    from flask import abort, g
    from app.db import get_db
    from app.services import access
    if g.get("user") is not None and not access.can_decide(get_db(), g.user):
        abort(403)



def _parse_value(text):
    text = (text or "").strip()
    if text == "":
        return None
    try:
        return json.loads(text)
    except ValueError:
        try:
            return json.loads(text.replace(",", ""))
        except ValueError:
            return text


@bp.route("/")
def index():
    conn = get_db()
    status = request.args.get("status") or None
    return render_template("proposals.html", items=proposals.list_all(conn, status), status=status)


@bp.route("/<int:pid>")
def detail(pid):
    conn = get_db()
    p = proposals.get(conn, pid)
    if not p:
        abort(404)
    version = versions.get_version(conn, p["result_version_id"]) if p["result_version_id"] else None
    return render_template("proposal_detail.html", p=p, version=version, can_undo=proposals.can_undo(conn, p))


@bp.route("/<int:pid>/save", methods=["POST"])
@decide_required
def save(pid):
    conn = get_db()
    p = proposals.get(conn, pid)
    if not p:
        abort(404)
    entries = []
    for i, d in enumerate(p["diff_obj"]):
        raw = request.form.get(f"proposed_{i}")
        new = _parse_value(raw)
        entries.append({"index": i, "proposed": new, "edited": new != d.get("proposed"),
                        "include": request.form.get(f"include_{i}") == "1",
                        "checked": request.form.get(f"checked_{i}") == "1",
                        "source_ref": request.form.get(f"source_ref_{i}", "").strip(),
                        "source_url": request.form.get(f"source_url_{i}", "").strip()})
    try:
        proposals.update(conn, pid, entries, request.form.getlist("expected"), actor())
        if request.form.get("action") == "approve":
            result = proposals.approve(conn, pid, actor())
            conn.commit()
            if result["status"] == "applied":
                rs = result.get("reinspect") or {}
                flash(f"회귀 테스트 통과 → 기준 반영 완료. 영향 문서 재검수 {rs.get('documents', 0)}건, 결과 변경 {rs.get('changed_documents', 0)}건", "ok")
            else:
                flash("회귀 테스트 실패로 반영이 차단되었습니다. 실패 케이스를 확인하세요.", "error")
            return redirect(url_for("proposals.detail", pid=pid))
        conn.commit()
        flash("저장했습니다.", "ok")
    except proposals.ProposalError as e:
        conn.rollback()
        flash(str(e), "error")
    return redirect(url_for("proposals.detail", pid=pid))


@bp.route("/<int:pid>/undo", methods=["POST"])
@decide_required
def undo(pid):
    """반영 취소(사유 필수): 반영 전 값으로 새 기준 버전 + 영향 문서 재검수."""
    conn = get_db()
    try:
        res = proposals.undo(conn, pid, actor(), request.form.get("reason", ""))
        conn.commit()
        rs = (res or {}).get("reinspect") or {}
        flash(f"반영을 취소했습니다. 반영 전 기준으로 돌아갔고 영향 문서 {rs.get('documents', 0)}건을 다시 검사했습니다.", "ok")
    except proposals.ProposalError as e:
        conn.rollback()
        flash(str(e), "error")
    return redirect(url_for("proposals.detail", pid=pid))


@bp.route("/<int:pid>/reject", methods=["POST"])
@decide_required
def reject(pid):
    conn = get_db()
    try:
        proposals.reject(conn, pid, actor(), request.form.get("note", ""))
        conn.commit()
        flash("반려했습니다.", "ok")
    except proposals.ProposalError as e:
        flash(str(e), "error")
    return redirect(url_for("proposals.detail", pid=pid))
