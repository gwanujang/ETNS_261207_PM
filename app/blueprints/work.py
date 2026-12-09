"""작업 화면(메인): 작업 시작 → 시트 + 피드백 패널. 내 문서, 기준 변경 소식, 작업 API."""
from flask import Blueprint, abort, flash, g, jsonify, redirect, render_template, request, send_file, url_for
import io

from app.blueprints.auth import actor, admin_required, decide_required

from app.db import now_str
from app.db import get_db, loads, one, rows
from app.services.fixing import fixer
from app.services import access, audit, impact, documents, esrm_service, followup, issues, settings_service, tracker, workspace
from app.services.inspection import engine
from app.services.inspection.document import TemplateError
from app.services.ruleset import versions
from config.settings import STAGE_LABEL

bp = Blueprint("work", __name__)


def _doc_or_404(conn, doc_id):
    d = access.doc_for_user(conn, g.user, doc_id)   # 배정되지 않은 고객사 문서는 없는 것처럼 404(+감사 로그)
    if d["deleted_at"]:
        flash(f"삭제된 문서입니다({d['deleted_at'][:16]} {d['deleted_by'] or ''}). 관리자는 [내 문서]의 '삭제된 문서 보기'에서 복원할 수 있습니다.", "error")
        abort(redirect(url_for("work.my_documents")))
    return d


def _requests(conn):
    reqs = [r for r in esrm_service.adapter(conn).list_requests(conn) if r["request_no"] != esrm_service.SYSTEM_REQUEST_NO]
    return documents.workable_requests(conn, access.filter_requests(conn, g.user, reqs))


# ── 화면 ─────────────────────────────────────────────────
@bp.route("/work")
def start():
    """첫 화면(모두 같은 작업 화면): 기준 확인 필요(결정 권한자) · 결재 대기(내부 결재 중 운영 권한자) · 새 작업 · 급한 순서
    · 팀 현황(운영 권한자). 운영 권한자는 ?view=담당자아이디 로 그 담당자의 급한 순서를 볼 수 있다."""
    conn = get_db()
    from app.services import admin_home, resume
    is_admin = g.user["role"] == "admin"
    view_user = None
    if is_admin and request.args.get("view"):
        view_user = one(conn, "SELECT * FROM users WHERE username=? AND role='operator'", (request.args["view"],))
    who = view_user or g.user
    recent, urgent_total = resume.urgent(conn, who, limit=8)
    home = None if view_user else admin_home.build(conn, g.user)
    view_clients = [r["client_code"] for r in rows(conn, "SELECT client_code FROM user_clients WHERE user_id=? ORDER BY client_code",
                                                    (view_user["id"],))] if view_user else []
    years = sorted(versions.tax_years(conn), reverse=True)
    onboard = not view_user and workspace.get_prefs(conn, g.user["id"], "onboarded") is None
    reqs = _requests(conn)
    from app.services import next_steps
    fresh = [] if view_user else next_steps.new_requests(conn, reqs)     # 시작 전 요청(업로드 칸 바로 위)
    return render_template("work_start.html", reqs=reqs, years=years, recent=recent, urgent_total=urgent_total,
                           onboard=onboard, home=home, view_user=view_user, view_clients=view_clients,
                           fresh=fresh, sel_req=request.args.get("req", ""))


@bp.route("/work/upload", methods=["POST"])
def upload():
    conn = get_db()
    f = request.files.get("file")
    if not f or not f.filename:
        flash("엑셀 파일을 선택하세요.", "error")
        return redirect(url_for("work.start"))
    request_no = request.form.get("request_no", "")
    access.check_request(conn, g.user, request_no)
    data = f.read()
    try:
        req, tax_year, existing = documents.request_target(conn, request_no)
    except documents.UploadError as e:
        flash(str(e), "error")
        return redirect(url_for("work.start"))
    # 고객사·귀속연도 1건 = 문서 1개: 이미 문서가 있으면(재검수 포함) 그 문서의 새 판으로 넣는다
    if existing and existing["closed_at"] and documents.request_kind(req) == "reinspect":
        why = f"{req['request_type']} 요청({request_no}) 파일 도착"
        if not access.can_decide(conn, g.user):              # 내부 결재 사용 중: 운영 권한자에게 마감 해제 요청
            impact.request_unlock(conn, existing, actor(), why)
            conn.commit()
            flash("마감된 문서라 아직 넣지 않았습니다. 관리자에게 마감 해제를 요청했습니다 — 해제되면 이 파일을 다시 올려 주세요.", "error")
            return redirect(url_for("work.doc", doc_id=existing["id"]))
        impact.reopen_document(conn, existing, actor(), why)  # 재검수 = 다음 회차: 마감을 풀고 새 판으로 넣는다
        existing = one(conn, "SELECT * FROM documents WHERE id=?", (existing["id"],))
    if existing:
        try:
            r = documents.add_version(conn, existing, f.filename, data, actor(), request_no=request_no)
            if r["status"] == "added":
                workspace.recheck(conn, existing, actor())
            conn.commit()
        except TemplateError as e:
            conn.rollback()
            flash("양식이 맞지 않아 열 수 없습니다: " + " / ".join(e.problems), "error")
            return redirect(url_for("work.doc", doc_id=existing["id"]))
        except documents.UploadError as e:
            conn.rollback()
            flash(str(e), "error")
            return redirect(url_for("work.doc", doc_id=existing["id"]))
        where = f"{req.get('client_name') or req['client_code']} {tax_year} 귀속 작업 문서(#{existing['id']})"
        if r["status"] == "same":
            flash(f"{where}와 같은 내용이라 그대로 이어서 엽니다.", "ok")
        else:
            flash(f"{req['request_type']}: {where}에 새 판(v{r['version']})으로 넣고 다시 검사했습니다. "
                  "이전 처리 기록은 그대로 이어집니다.", "ok")
        return redirect(url_for("work.doc", doc_id=existing["id"]))
    try:
        doc = documents.save_upload(conn, f.filename, data, request_no, tax_year, actor())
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
    request_no = request.form.get("request_no", "")
    access.check_request(conn, g.user, request_no)
    try:
        req, tax_year, existing = documents.request_target(conn, request_no)
    except documents.UploadError as e:
        flash(str(e), "error")
        return redirect(url_for("work.start"))
    if existing:   # 고객사·귀속연도 1건 = 문서 1개
        flash(f"{req.get('client_name') or req['client_code']} {tax_year} 귀속은 이미 작업 문서(#{existing['id']})가 있어 그 문서를 엽니다.", "ok")
        return redirect(url_for("work.doc", doc_id=existing["id"]))
    try:
        doc = workspace.create_blank(conn, request_no, tax_year, actor())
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
    audit.log_view(conn, actor(), "DOCUMENT_VIEW", "document", doc_id, {"client_code": d["client_code"]})
    req = esrm_service.adapter(conn).get_request(conn, d.get("latest_request_no") or d["esrm_request_no"])
    from app.services import rule_brief
    return render_template("work.html", d=d, req=req, stage_labels=workspace.stages_cfg()["labels"],
                           brief=rule_brief.for_document(conn, d))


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
           "(SELECT COUNT(*) FROM issues i WHERE i.document_id=d.id AND i.status<>'accepted') AS iss_n, "
           "(SELECT COUNT(*) FROM issues i WHERE i.document_id=d.id AND i.status='resolved') AS iss_res, "
           "(SELECT COUNT(*) FROM issues i WHERE i.document_id=d.id AND i.status='waiting') AS iss_wait, "
           "(SELECT COUNT(*) FROM esrm_outbox o WHERE o.request_no=d.esrm_request_no) AS esrm_n "
           "FROM documents d LEFT JOIN work_summary s ON s.document_id=d.id "
           "LEFT JOIN esrm_mock_requests r ON r.request_no=d.esrm_request_no WHERE "
           + ("d.deleted_at IS NOT NULL" if show_deleted else "d.deleted_at IS NULL"))
    scope, args = access.scope_sql(conn, g.user)
    sql += scope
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
        if access.can_see_client(conn, g.user, e["client_code"]):
            events.setdefault(e["request_no"], []).append(e)
    clients = sorted({(r["client_code"], r["client_name"]) for r in _requests(conn)})
    outbox = {r["status"]: r["n"] for r in rows(conn, "SELECT status, COUNT(*) n FROM esrm_outbox GROUP BY status")}
    n_deleted = conn.execute("SELECT COUNT(*) FROM documents WHERE deleted_at IS NOT NULL").fetchone()[0]
    return render_template("documents.html", docs=docs, f=f, clients=clients, events=events,
                           show_deleted=show_deleted, n_deleted=n_deleted,
                           years=sorted(versions.tax_years(conn), reverse=True), EVENT_TYPES=esrm_service.EVENT_TYPES,
                           outbox=outbox)


@bp.route("/issues")
def open_issues():
    """예전 '미해결·요청' 화면: 고객사·연도마다 문서가 하나라 첫 화면 '급한 순서'와 같은 내용이어서 없앴다(옛 링크는 첫 화면으로)."""
    return redirect(url_for("work.start"))


@bp.route("/news")
def news():
    conn = get_db()
    items = rows(conn, "SELECT * FROM amendment_items WHERE stage<>'new' ORDER BY CASE stage WHEN 'closed' THEN 1 ELSE 0 END, updated_at DESC")
    scope, sargs = access.scope_sql(conn, g.user)
    doc_years = {r["tax_year"]: r["n"] for r in rows(conn, "SELECT tax_year, COUNT(*) n FROM documents d WHERE deleted_at IS NULL"
                                                         + scope + " GROUP BY tax_year", sargs)}
    for it in items:
        it["links"] = sorted({l["rule_id"] for l in rows(conn, "SELECT rule_id FROM amendment_rule_links WHERE item_id=?", (it["id"],))})
        ty = it["tax_year"] or it["tax_year_suggested"]
        it["ty"] = ty
        it["history_only"] = tracker.is_history_only(it)
        it["my_docs"] = doc_years.get(ty, 0) if ty and it["stage"] not in ("closed",) and not it["history_only"] else 0
        last = one(conn, "SELECT occurred_on FROM amendment_stage_history WHERE item_id=? ORDER BY id DESC LIMIT 1", (it["id"],))
        it["since"] = last["occurred_on"] if last else None
        it["sys"] = impact.system_status(conn, it)
    sources = rows(conn, "SELECT * FROM law_sources ORDER BY id")
    from app.services import monitor, notify
    unread = {}
    for n in notify.list_for(conn, g.user, kind="stage_change", unread_only=True, limit=500):
        unread.setdefault(n["item_id"], n["id"])
    for it in items:
        it["unread_nid"] = unread.get(it["id"])
    items.sort(key=lambda it: 0 if it["unread_nid"] else 1)      # 새 소식을 위로(나머지 순서는 유지)
    return render_template("news.html", items=items, sources=sources, STAGE_LABEL=STAGE_LABEL, mon=monitor.status(conn),
                           new_count=len(unread), LEGAL_STEPS=impact.LEGAL_STEPS, SYSTEM_STEPS=impact.SYSTEM_STEPS)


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


CONFLICT_MSG = "다른 사용자가 먼저 이 문서를 수정했습니다. 최신 내용으로 새로 불러왔으니 확인 후 다시 진행하세요."


def _is_unique_violation(e):
    return any(c.__name__ in ("IntegrityError", "UniqueViolation") for c in type(e).__mro__)


def _conflict(conn, d, base, cur):
    conn.rollback()
    audit.log(conn, actor(), "EDIT_CONFLICT", "document", d["id"], {"base": base, "current": cur}, result="error", commit=True)
    return jsonify({"ok": False, "conflict": True, "error": CONFLICT_MSG}), 409


def _mutate(doc_id, fn, closed_ok=False):
    """작업 화면의 모든 변경. 화면이 본 수정본 번호(X-Base-Revision)가 지금 번호와 다르면 409로 막는다
    (다른 사람이 그사이 고친 내용을 모르고 덮어쓰지 않도록). 같은 순간 두 저장이 겹치면 수정본 번호 유일 제약이 막는다."""
    conn = get_db()
    d = _doc_or_404(conn, doc_id)
    if d["closed_at"] and not closed_ok:
        return _json_error(f"마감된 문서입니다({d['closed_at'][:16]} {d['closed_by'] or ''}). 고치려면 관리자가 마감을 해제해야 합니다.", 409)
    base = request.headers.get("X-Base-Revision", "")
    _p, cur = fixer.current_file(conn, d)
    if base.isdigit() and int(base) != cur:
        return _conflict(conn, d, int(base), cur)
    try:
        extra = fn(conn, d) or {}
        st = workspace.state(conn, d, actor())
        conn.commit()
    except (workspace.WorkError, issues.IssueError, followup.FollowupError, impact.CloseError) as e:
        conn.rollback()
        return _json_error(str(e))
    except Exception as e:
        if not _is_unique_violation(e):
            raise
        return _conflict(conn, d, base, None)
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
    return _mutate(doc_id, lambda conn, d: issues.set_owner(conn, d["id"], issue_id, owner, actor()), closed_ok=True)


@bp.route("/api/docs/<int:doc_id>/issues/<int:issue_id>/status", methods=["POST"])
def api_issue_status(doc_id, issue_id):
    data = request.get_json(silent=True) or {}
    return _mutate(doc_id, lambda conn, d: issues.transition(conn, d["id"], issue_id, data.get("status", ""), actor(),
                                                             (data.get("note") or "")[:500] or None,
                                                             is_admin=access.can_decide(conn, g.user)) and None, closed_ok=True)


@bp.route("/api/docs/<int:doc_id>/close", methods=["POST"])
def api_close(doc_id):
    """마감: 끝나지 않은 오류가 있으면 사유가 있어야 한다. 마감 뒤에는 기준 변경 재검수가 결과를 덮어쓰지 않는다."""
    data = request.get_json(silent=True) or {}

    def fn(conn, d):
        reason = (data.get("reason") or "").strip()[:500]
        left = impact.close_document(conn, d, actor(), force=bool(reason))
        if left:
            audit.log(conn, actor(), "DOCUMENT_CLOSE_REASON", "document", d["id"], {"reason": reason, "unfinished": left})
        d.update(closed_at=now_str(), closed_by=actor())
    return _mutate(doc_id, fn, closed_ok=True)


@bp.route("/api/docs/<int:doc_id>/unlock-request", methods=["POST"])
def api_unlock_request(doc_id):
    data = request.get_json(silent=True) or {}

    def fn(conn, d):
        impact.request_unlock(conn, d, actor(), data.get("reason"))
        d.update(one(conn, "SELECT * FROM documents WHERE id=?", (d["id"],)))
    return _mutate(doc_id, fn, closed_ok=True)


@bp.route("/api/docs/<int:doc_id>/reopen", methods=["POST"])
@decide_required
def api_reopen(doc_id):
    data = request.get_json(silent=True) or {}

    def fn(conn, d):
        impact.reopen_document(conn, d, actor(), (data.get("reason") or "")[:500], rerun=bool(data.get("rerun")))
        d.update(closed_at=None, closed_by=None)
    return _mutate(doc_id, fn, closed_ok=True)


@bp.route("/api/docs/<int:doc_id>/bulk-fix", methods=["POST"])
def api_bulk_fix(doc_id):
    rule_id = (request.get_json(silent=True) or {}).get("rule_id", "")
    return _mutate(doc_id, lambda conn, d: {"changes": workspace.bulk_fix(conn, d, rule_id, actor())})


@bp.route("/api/docs/<int:doc_id>/preview-fix", methods=["POST"])
def api_preview_fix(doc_id):
    """수정 미리보기(저장 안 함)."""
    conn = get_db()
    d = _doc_or_404(conn, doc_id)
    data = request.get_json(silent=True) or {}
    try:
        out = workspace.preview_fix(conn, d, data.get("key", ""), data.get("value"))
    except workspace.WorkError as e:
        return _json_error(str(e))
    finally:
        conn.rollback()
    return jsonify({"ok": True, **out})


@bp.route("/api/docs/<int:doc_id>/issues/<int:issue_id>/request-draft")
def api_request_draft(doc_id, issue_id):
    conn = get_db()
    d = _doc_or_404(conn, doc_id)
    try:
        out = followup.draft(conn, d, issue_id)
    except (followup.FollowupError, issues.IssueError) as e:
        return _json_error(str(e))
    finally:
        conn.rollback()
    return jsonify({"ok": True, **out})


@bp.route("/api/docs/<int:doc_id>/requests", methods=["POST"])
def api_request_create(doc_id):
    data = request.get_json(silent=True) or {}
    return _mutate(doc_id, lambda conn, d: followup.create(conn, d, data.get("issue_ids") or [], data.get("body"),
                                                           data.get("due_date"), data.get("channel"), actor()))


@bp.route("/api/docs/<int:doc_id>/requests/<int:rid>/reply", methods=["POST"])
def api_request_reply(doc_id, rid):
    data = request.get_json(silent=True) or {}
    return _mutate(doc_id, lambda conn, d: followup.reply(conn, d, rid, data.get("text"), actor()))


@bp.route("/api/docs/<int:doc_id>/requests/<int:rid>/cancel", methods=["POST"])
def api_request_cancel(doc_id, rid):
    return _mutate(doc_id, lambda conn, d: followup.cancel(conn, d, rid, actor()))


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
