"""작업 화면(메인): 작업 시작 → 시트 + 피드백 패널. 내 문서, 기준 변경 소식, 작업 API."""
from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, send_file, url_for
import io

from app.blueprints.auth import actor, admin_required
from app.db import now_str
from app.db import get_db, loads, one, rows
from app.services import audit, documents, esrm_service, issues, settings_service, tracker, workspace
from app.services.inspection import engine
from app.services.inspection.document import TemplateError
from app.services.ruleset import versions
from config.settings import STAGE_LABEL

bp = Blueprint("work", __name__)


def _doc_or_404(conn, doc_id):
    d = one(conn, "SELECT * FROM documents WHERE id=?", (doc_id,))
    if not d:
        abort(404)
    if d["deleted_at"]:
        flash(f"삭제된 문서입니다({d['deleted_at'][:16]} {d['deleted_by'] or ''}). 관리자는 [내 문서]의 '삭제된 문서 보기'에서 복원할 수 있습니다.", "error")
        abort(redirect(url_for("work.my_documents")))
    return d


def _requests(conn):
    return [r for r in esrm_service.adapter(conn).list_requests(conn) if r["request_no"] != esrm_service.SYSTEM_REQUEST_NO]


# ── 화면 ─────────────────────────────────────────────────
@bp.route("/work")
def start():
    conn = get_db()
    recent = rows(conn, "SELECT d.*, s.open_count, s.stage1, s.stage2, r.client_name FROM documents d "
                        "LEFT JOIN work_summary s ON s.document_id=d.id "
                        "LEFT JOIN esrm_mock_requests r ON r.request_no=d.esrm_request_no WHERE d.deleted_at IS NULL "
                        "ORDER BY COALESCE((SELECT MAX(created_at) FROM change_log c WHERE c.document_id=d.id), d.uploaded_at) DESC LIMIT 5")
    years = sorted(versions.tax_years(conn), reverse=True)
    onboard = workspace.get_prefs(conn, g.user["id"], "onboarded") is None
    return render_template("work_start.html", reqs=_requests(conn), years=years, recent=recent, onboard=onboard)


@bp.route("/work/upload", methods=["POST"])
def upload():
    conn = get_db()
    f = request.files.get("file")
    if not f or not f.filename:
        flash("엑셀 파일을 선택하세요.", "error")
        return redirect(url_for("work.start"))
    try:
        doc = documents.save_upload(conn, f.filename, f.read(), request.form.get("request_no", ""),
                                    int(request.form.get("tax_year", 0)), actor())
        engine.run_inspection(conn, doc["id"], actor())
        if settings_service.get(conn, "fix_mode") == "auto":
            workspace.auto_fix(conn, doc)
        conn.commit()
    except TemplateError as e:
        conn.rollback()
        flash("양식이 맞지 않아 열 수 없습니다: " + " / ".join(e.problems), "error")
        return redirect(url_for("work.start"))
    except (documents.UploadError, ValueError) as e:
        conn.rollback()
        flash(str(e), "error")
        return redirect(url_for("work.start"))
    return redirect(url_for("work.doc", doc_id=doc["id"]))


@bp.route("/work/new", methods=["POST"])
def new():
    conn = get_db()
    try:
        doc = workspace.create_blank(conn, request.form.get("request_no", ""), int(request.form.get("tax_year", 0)), actor())
        conn.commit()
    except (documents.UploadError, ValueError) as e:
        conn.rollback()
        flash(str(e), "error")
        return redirect(url_for("work.start"))
    return redirect(url_for("work.doc", doc_id=doc["id"]))


@bp.route("/work/<int:doc_id>")
def doc(doc_id):
    conn = get_db()
    d = _doc_or_404(conn, doc_id)
    req = esrm_service.adapter(conn).get_request(conn, d["esrm_request_no"])
    return render_template("work.html", d=d, req=req, stage_labels=workspace.stages_cfg()["labels"])


@bp.route("/work/<int:doc_id>/download")
def download(doc_id):
    conn = get_db()
    d = _doc_or_404(conn, doc_id)
    data = workspace.download_bytes(conn, d)
    audit.log(conn, actor(), "REPORT_DOWNLOAD", "document", doc_id, {"what": "working copy"}, commit=True)
    stem = d["original_name"].rsplit(".", 1)[0]
    return send_file(io.BytesIO(data), as_attachment=True, download_name=f"{stem}_수정본.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.route("/documents/<int:doc_id>/delete", methods=["POST"])
@admin_required
def delete_document(doc_id):
    """관리자 삭제(소프트 삭제): 목록·재검수·다른 문서 부양가족 대조에서 빠지고, 검수·수정·ESRM 기록은 남는다. 복원 가능."""
    conn = get_db()
    d = one(conn, "SELECT * FROM documents WHERE id=?", (doc_id,))
    if not d:
        abort(404)
    if not d["deleted_at"]:
        conn.execute("UPDATE documents SET deleted_at=?, deleted_by=? WHERE id=?", (now_str(), actor(), doc_id))
        audit.log(conn, actor(), "DOCUMENT_DELETE", "document", doc_id,
                  {"name": d["original_name"], "esrm_request_no": d["esrm_request_no"], "reason": request.form.get("reason", "")})
        conn.commit()
        flash(f"'{d['original_name']}'을(를) 삭제했습니다. '삭제된 문서 보기'에서 복원할 수 있습니다.", "ok")
    return redirect(request.form.get("next") or url_for("work.my_documents"))


@bp.route("/documents/<int:doc_id>/restore", methods=["POST"])
@admin_required
def restore_document(doc_id):
    conn = get_db()
    d = one(conn, "SELECT * FROM documents WHERE id=?", (doc_id,))
    if not d:
        abort(404)
    if d["deleted_at"]:
        conn.execute("UPDATE documents SET deleted_at=NULL, deleted_by=NULL WHERE id=?", (doc_id,))
        audit.log(conn, actor(), "DOCUMENT_RESTORE", "document", doc_id, {"name": d["original_name"]})
        conn.commit()
        flash(f"'{d['original_name']}'을(를) 복원했습니다.", "ok")
    return redirect(url_for("work.my_documents"))


@bp.route("/documents")
def my_documents():
    conn = get_db()
    f = {k: (request.args.get(k) or "").strip() for k in ("q", "client_code", "tax_year", "deleted")}
    show_deleted = f["deleted"] == "1" and g.user["role"] == "admin"
    sql = ("SELECT d.*, s.open_count, s.stage1, s.stage2, s.revision_no, r.client_name, "
           "(SELECT COUNT(*) FROM esrm_outbox o WHERE o.request_no=d.esrm_request_no) AS esrm_n "
           "FROM documents d LEFT JOIN work_summary s ON s.document_id=d.id "
           "LEFT JOIN esrm_mock_requests r ON r.request_no=d.esrm_request_no WHERE "
           + ("d.deleted_at IS NOT NULL" if show_deleted else "d.deleted_at IS NULL"))
    args = []
    if f["q"]:
        sql += " AND (d.esrm_request_no LIKE ? OR d.original_name LIKE ?)"
        args += [f"%{f['q']}%", f"%{f['q']}%"]
    if f["client_code"]:
        sql += " AND d.client_code=?"
        args.append(f["client_code"])
    if f["tax_year"].isdigit():
        sql += " AND d.tax_year=?"
        args.append(int(f["tax_year"]))
    docs = rows(conn, sql + " ORDER BY d.id DESC LIMIT 300", args)
    events = {}
    for e in esrm_service.history(conn, limit=2000):
        events.setdefault(e["request_no"], []).append(e)
    clients = sorted({(r["client_code"], r["client_name"]) for r in _requests(conn)})
    outbox = {r["status"]: r["n"] for r in rows(conn, "SELECT status, COUNT(*) n FROM esrm_outbox GROUP BY status")}
    n_deleted = conn.execute("SELECT COUNT(*) FROM documents WHERE deleted_at IS NOT NULL").fetchone()[0]
    return render_template("documents.html", docs=docs, f=f, clients=clients, events=events,
                           show_deleted=show_deleted, n_deleted=n_deleted,
                           years=sorted(versions.tax_years(conn), reverse=True), EVENT_TYPES=esrm_service.EVENT_TYPES,
                           outbox=outbox)


@bp.route("/news")
def news():
    conn = get_db()
    items = rows(conn, "SELECT * FROM amendment_items WHERE stage<>'new' ORDER BY CASE stage WHEN 'closed' THEN 1 ELSE 0 END, updated_at DESC")
    doc_years = {r["tax_year"]: r["n"] for r in rows(conn, "SELECT tax_year, COUNT(*) n FROM documents WHERE deleted_at IS NULL GROUP BY tax_year")}
    for it in items:
        it["links"] = sorted({l["rule_id"] for l in rows(conn, "SELECT rule_id FROM amendment_rule_links WHERE item_id=?", (it["id"],))})
        ty = it["tax_year"] or it["tax_year_suggested"]
        it["ty"] = ty
        it["history_only"] = tracker.is_history_only(it)
        it["my_docs"] = doc_years.get(ty, 0) if ty and it["stage"] not in ("closed",) and not it["history_only"] else 0
        last = one(conn, "SELECT occurred_on FROM amendment_stage_history WHERE item_id=? ORDER BY id DESC LIMIT 1", (it["id"],))
        it["since"] = last["occurred_on"] if last else None
        prop = one(conn, "SELECT id, status FROM rule_change_proposals WHERE item_id=? ORDER BY id DESC LIMIT 1", (it["id"],))
        it["proposal"] = prop
    sources = rows(conn, "SELECT * FROM law_sources ORDER BY id")
    return render_template("news.html", items=items, sources=sources, STAGE_LABEL=STAGE_LABEL)


# ── API(JSON) ────────────────────────────────────────────
def _json_error(msg, code=400):
    return jsonify({"ok": False, "error": msg}), code


@bp.route("/api/docs/<int:doc_id>/state")
def api_state(doc_id):
    conn = get_db()
    d = _doc_or_404(conn, doc_id)
    st = workspace.state(conn, d)
    conn.commit()
    return jsonify(st)


@bp.route("/api/validate-row", methods=["POST"])
def api_validate_row():
    """한 행 검사(룰 코드만, LLM 미사용): {sheet, values, row?, tax_year, document_id?} → 그 행의 오류 목록."""
    conn = get_db()
    data = request.get_json(silent=True) or {}
    d = None
    if data.get("document_id"):
        d = _doc_or_404(conn, int(data["document_id"]))
    try:
        found = workspace.validate_row(conn, data.get("tax_year") or (d["tax_year"] if d else 0), data.get("sheet"),
                                       data.get("values") or {}, data.get("row"), d)
    except (workspace.WorkError, ValueError, TypeError) as e:
        return _json_error(str(e))
    return jsonify({"ok": True, "sheet": data.get("sheet"), "row": data.get("row"), "findings": found})


def _mutate(doc_id, fn):
    conn = get_db()
    d = _doc_or_404(conn, doc_id)
    try:
        extra = fn(conn, d) or {}
        st = workspace.state(conn, d, actor())
        conn.commit()
    except (workspace.WorkError, issues.IssueError) as e:
        conn.rollback()
        return _json_error(str(e))
    return jsonify({"ok": True, **extra, "state": st})


@bp.route("/api/docs/<int:doc_id>/edits", methods=["POST"])
def api_edits(doc_id):
    edits = (request.get_json(silent=True) or {}).get("edits") or []
    return _mutate(doc_id, lambda conn, d: {"changes": workspace.apply_edits(conn, d, edits, "manual_edited", actor())})


@bp.route("/api/docs/<int:doc_id>/fix", methods=["POST"])
def api_fix(doc_id):
    data = request.get_json(silent=True) or {}
    return _mutate(doc_id, lambda conn, d: {"changes": workspace.fix(conn, d, data.get("key", ""), actor(), data.get("value"))})


@bp.route("/api/docs/<int:doc_id>/skip", methods=["POST"])
def api_skip(doc_id):
    data = request.get_json(silent=True) or {}
    return _mutate(doc_id, lambda conn, d: workspace.skip(conn, d, data.get("key", ""), actor(), undo=bool(data.get("undo"))))


@bp.route("/api/docs/<int:doc_id>/revert", methods=["POST"])
def api_revert(doc_id):
    data = request.get_json(silent=True) or {}
    return _mutate(doc_id, lambda conn, d: workspace.revert(conn, d, int(data.get("change_id") or 0), actor()))


@bp.route("/api/docs/<int:doc_id>/recheck", methods=["POST"])
def api_recheck(doc_id):
    return _mutate(doc_id, lambda conn, d: {"run": workspace.recheck(conn, d, actor())["run_code"]})


@bp.route("/api/docs/<int:doc_id>/issues/<int:issue_id>/owner", methods=["POST"])
def api_issue_owner(doc_id, issue_id):
    owner = (request.get_json(silent=True) or {}).get("owner", "")
    return _mutate(doc_id, lambda conn, d: issues.set_owner(conn, d["id"], issue_id, owner, actor()))


@bp.route("/api/docs/<int:doc_id>/issues/<int:issue_id>/status", methods=["POST"])
def api_issue_status(doc_id, issue_id):
    data = request.get_json(silent=True) or {}
    return _mutate(doc_id, lambda conn, d: issues.transition(conn, d["id"], issue_id, data.get("status", ""), actor(),
                                                             (data.get("note") or "")[:500] or None))


@bp.route("/api/docs/<int:doc_id>/issues/<int:issue_id>/timeline")
def api_issue_timeline(doc_id, issue_id):
    conn = get_db()
    d = _doc_or_404(conn, doc_id)
    try:
        return jsonify({"ok": True, "events": issues.timeline(conn, d["id"], issue_id),
                        "status_labels": issues.STATUS})
    except issues.IssueError as e:
        return _json_error(str(e), 404)


@bp.route("/api/docs/<int:doc_id>/fix-mode", methods=["POST"])
def api_fix_mode(doc_id):
    mode = "auto" if (request.get_json(silent=True) or {}).get("mode") == "auto" else "confirm"

    def fn(conn, d):
        before = settings_service.get(conn, "fix_mode")
        if mode != before:
            settings_service.set_value(conn, "fix_mode", mode, actor())
            audit.log(conn, actor(), "SETTING_CHANGE", "setting", "fix_mode", {"before": before, "after": mode})
        return {"auto_changes": workspace.auto_fix(conn, d) if mode == "auto" else []}
    return _mutate(doc_id, fn)


@bp.route("/api/onboarded", methods=["POST"])
def api_onboarded():
    conn = get_db()
    workspace.set_pref(conn, g.user["id"], "onboarded", "1")
    conn.commit()
    return jsonify({"ok": True})
