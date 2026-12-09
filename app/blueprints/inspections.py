"""문서 검수: 업로드 → 리포트 → 확인 후 수정/자동 수정 → 수정본·변경 이력·되돌리기."""
import io
from urllib.parse import quote

from flask import Blueprint, abort, flash, g, redirect, render_template, request, send_file, url_for

from app.blueprints.auth import actor
from app.db import get_db, loads, one, rows
from app.services import access, audit, documents, esrm_service, reinspect, settings_service
from app.services.fixing import fixer
from app.services.fixing.safety import labels
from app.services.inspection import engine, report_xlsx
from app.services.inspection.document import TemplateError
from app.services.ruleset import versions
from app.db import storage_path

bp = Blueprint("inspections", __name__, url_prefix="/inspections")


def _run_or_404(conn, run_code):
    run = one(conn, "SELECT * FROM inspection_runs WHERE run_code=?", (run_code,))
    if not run:
        abort(404)
    access.doc_for_user(conn, g.user, run["document_id"])
    return run


@bp.route("/")
def index():
    """v2.1: 문서 목록은 '내 문서'로."""
    return redirect(url_for("work.my_documents"))


@bp.route("/upload", methods=["POST"])
def upload():
    conn = get_db()
    f = request.files.get("file")
    access.check_request(conn, g.user, request.form.get("request_no", ""))
    if not f or not f.filename:
        flash("파일을 선택하세요.", "error")
        return redirect(url_for("work.start"))
    try:
        doc = documents.save_upload(conn, f.filename, f.read(), request.form.get("request_no", ""),
                                    int(request.form.get("tax_year", 0)), actor())
        run = engine.run_inspection(conn, doc["id"], actor())
        auto = None
        if settings_service.get(conn, "fix_mode") == "auto":
            auto = fixer.auto_fix_run(conn, run["id"])
        conn.commit()
    except TemplateError as e:
        conn.rollback()
        flash("양식이 맞지 않아 검수를 중단했습니다: " + " / ".join(e.problems), "error")
        return redirect(url_for("work.start"))
    except (documents.UploadError, ValueError) as e:
        conn.rollback()
        flash(str(e), "error")
        return redirect(url_for("work.start"))
    return redirect(url_for("work.doc", doc_id=run["document_id"]))


@bp.route("/<run_code>")
def report(run_code):
    """v2.1: 별도 리포트 대신 작업 화면."""
    run = _run_or_404(get_db(), run_code)
    return redirect(url_for("work.doc", doc_id=run["document_id"]))


@bp.route("/<run_code>/decide", methods=["POST"])
def decide(run_code):
    conn = get_db()
    run = _run_or_404(conn, run_code)
    action = request.form.get("action")
    ids = [int(x) for x in request.form.getlist("ids") if x.isdigit()]
    if request.form.get("id", "").isdigit():
        ids = [int(request.form["id"])]
    if action == "bulk_high":
        ids = [f["id"] for f in engine.run_findings(conn, run["id"])
               if f["status"] == "pending" and f["confidence_grade"] == "high" and f["suggested_value"] is not None
               and "eligibility" not in loads(f["auto_excluded_reasons"], [])]
        action = "bulk"
    if not ids:
        flash("처리할 오류를 선택하세요.", "error")
        return redirect(url_for("inspections.report", run_code=run_code))
    if action == "skip":
        done = fixer.skip(conn, run["id"], ids, actor())
        conn.commit()
        flash(f"건너뜀 {len(done)}건", "ok")
    elif action in ("approve", "bulk", "edit"):
        edited = {}
        if action == "edit":
            edited = {ids[0]: request.form.get("value", "")}
        result = fixer.apply_fixes(conn, run["id"], ids, "bulk" if action == "bulk" else "confirm", actor(), edited=edited)
        conn.commit()
        msg = f"수정 반영 {len(result['applied'])}건"
        if result["skipped"]:
            msg += " · 제외: " + "; ".join(f"#{i} {why}" for i, why in result["skipped"][:5])
        flash(msg, "ok" if result["applied"] else "error")
    else:
        abort(400)
    return redirect(url_for("inspections.report", run_code=run_code, **{k: v for k, v in request.args.items()}))


@bp.route("/changes/<int:change_id>/revert", methods=["POST"])
def revert(change_id):
    conn = get_db()
    ch = one(conn, "SELECT * FROM change_log WHERE id=?", (change_id,))
    if not ch:
        abort(404)
    try:
        fixer.revert_change(conn, change_id, actor())
        conn.commit()
        flash("되돌렸습니다(새 버전 파일 생성, 오류는 대기 상태로 복귀).", "ok")
    except fixer.FixError as e:
        flash(str(e), "error")
    nxt = request.form.get("next") or ""
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("inspections.index"))


@bp.route("/<run_code>/rerun", methods=["POST"])
def rerun(run_code):
    conn = get_db()
    run = _run_or_404(conn, run_code)
    new = engine.run_inspection(conn, run["document_id"], actor(), trigger="manual", parent_run_id=run["id"])
    conn.commit()
    flash(f"현재 기준으로 다시 검수했습니다: 오류 {new['finding_count']}건", "ok")
    return redirect(url_for("inspections.report", run_code=new["run_code"]))


def _send(conn, data_or_path, name, what, target):
    audit.log(conn, actor(), "REPORT_DOWNLOAD", "document", target, {"what": what}, commit=True)
    kwargs = {"as_attachment": True, "download_name": name,
              "mimetype": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
    if isinstance(data_or_path, bytes):
        return send_file(io.BytesIO(data_or_path), **kwargs)
    return send_file(data_or_path, **kwargs)


@bp.route("/<run_code>/report.xlsx")
def download_report(run_code):
    conn = get_db()
    run = _run_or_404(conn, run_code)
    return _send(conn, report_xlsx.build(conn, run["id"]), f"검수리포트_{run_code}.xlsx", "report", run["document_id"])


@bp.route("/revisions/<int:rev_id>")
def download_revision(rev_id):
    conn = get_db()
    rev = one(conn, "SELECT r.*, d.original_name FROM revisions r JOIN documents d ON d.id=r.document_id WHERE r.id=?", (rev_id,))
    if not rev:
        abort(404)
    access.doc_for_user(conn, g.user, rev["document_id"])
    stem = rev["original_name"].rsplit(".", 1)[0]
    return _send(conn, storage_path(rev["file_path"]), f"{stem}_v{rev['version_no']}.xlsx", f"revision v{rev['version_no']}", rev["document_id"])


@bp.route("/documents/<int:doc_id>/original")
def download_original(doc_id):
    conn = get_db()
    d = access.doc_for_user(conn, g.user, doc_id)
    return _send(conn, storage_path(d["stored_path"]), d["original_name"], "original", doc_id)
