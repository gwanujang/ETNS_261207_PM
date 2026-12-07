import uuid
from datetime import date, datetime

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for

from app import current_actor
from app.db import get_db, loads
from app.services import audit_service, rule_service
from app.services.review import engine, fixer, policy, report_xlsx
from app.services.review.explain import question
from config.settings import from_rel

bp = Blueprint("reviews", __name__)


@bp.route("/reviews")
def index():
    conn = get_db()
    runs = conn.execute("SELECT * FROM review_runs ORDER BY id DESC LIMIT 50").fetchall()
    years = [r[0] for r in conn.execute("SELECT DISTINCT tax_year FROM rules WHERE status='active' ORDER BY tax_year DESC")]
    return render_template("reviews.html", runs=runs, years=years or [date.today().year - 1])


@bp.route("/reviews/upload", methods=["POST"])
def upload():
    conn = get_db()
    f = request.files.get("file")
    tax_year = request.form.get("tax_year", type=int)
    if not f or not f.filename:
        flash("파일을 선택하세요.", "error")
        return redirect(url_for("reviews.index"))
    if not f.filename.lower().endswith(".xlsx"):
        flash(".xlsx 파일만 업로드할 수 있습니다.", "error")
        return redirect(url_for("reviews.index"))
    head = f.stream.read(4)
    f.stream.seek(0)
    if head != b"PK\x03\x04":
        flash("올바른 엑셀(.xlsx) 파일이 아닙니다.", "error")
        return redirect(url_for("reviews.index"))
    # 파일명은 서버가 생성한다(경로 조작 방지). 저장 위치는 프로젝트 폴더 안 uploads/ 로 고정.
    run_code = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    folder = current_app.config["UPLOAD_DIR"] / run_code
    folder.mkdir(parents=True, exist_ok=False)
    path = folder / "original.xlsx"
    f.save(path)
    display_name = f.filename.replace("\\", "/").split("/")[-1][:120]
    audit_service.log(conn, current_actor(), "FILE_UPLOAD", "file", run_code, {"filename": display_name})
    run_id = engine.run_review(conn, path, display_name, run_code, tax_year, current_actor())
    run = conn.execute("SELECT * FROM review_runs WHERE id=?", (run_id,)).fetchone()
    if run["status"] == "failed":
        flash(run["status_message"], "error")
    else:
        auto = conn.execute("SELECT COUNT(*) FROM fix_history WHERE run_id=? AND method='auto'", (run_id,)).fetchone()[0]
        flash(f"검수 완료: 오류 {run['error_count']}건" + (f", 자동 수정 {auto}건" if auto else ""), "ok")
    return redirect(url_for("reviews.detail", run_id=run_id))


def _get_run(run_id):
    run = get_db().execute("SELECT * FROM review_runs WHERE id=?", (run_id,)).fetchone()
    if not run:
        abort(404)
    return run


@bp.route("/reviews/<int:run_id>")
def detail(run_id):
    conn = get_db()
    run = _get_run(run_id)
    ftype, fconf, fstatus = request.args.get("type"), request.args.get("conf"), request.args.get("status")
    sql, args = "SELECT * FROM review_findings WHERE run_id=?", [run_id]
    if ftype:
        sql += " AND check_type=?"
        args.append(ftype)
    if fconf:
        sql += " AND confidence=?"
        args.append(fconf)
    if fstatus:
        sql += " AND status=?"
        args.append(fstatus)
    findings = []
    for f in conn.execute(sql + " ORDER BY seq", args).fetchall():
        d = dict(f)
        d["question"] = question(d)
        d["reasons"] = policy.labels(loads(d["confirm_reasons"], []))
        findings.append(d)
    allf = conn.execute("SELECT check_type, confidence, status, impact_amount FROM review_findings WHERE run_id=?", (run_id,)).fetchall()
    summary = {
        "by_type": {t: sum(1 for x in allf if x["check_type"] == t) for t in ("CALC", "RULE", "INPUT", "ANOMALY")},
        "by_conf": {c: sum(1 for x in allf if x["confidence"] == c) for c in ("high", "medium", "low")},
        "by_status": {s: sum(1 for x in allf if x["status"] == s) for s in ("pending", "fixed", "skipped")},
    }
    history = conn.execute("SELECT * FROM fix_history WHERE run_id=? ORDER BY id DESC", (run_id,)).fetchall()
    return render_template("review_detail.html", run=run, findings=findings, summary=summary, history=history,
                           filters={"type": ftype, "conf": fconf, "status": fstatus})


@bp.route("/reviews/<int:run_id>/findings/<int:fid>/basis")
def basis(run_id, fid):
    conn = get_db()
    f = conn.execute("SELECT * FROM review_findings WHERE id=? AND run_id=?", (fid, run_id)).fetchone()
    if not f:
        abort(404)
    rule = rule_service.get_version(conn, f["rule_id"], f["rule_version"]) if f["rule_id"] else None
    return render_template("basis.html", f=f, rule=rule, run=_get_run(run_id),
                           reasons=policy.labels(loads(f["confirm_reasons"], [])))


@bp.route("/reviews/<int:run_id>/fix", methods=["POST"])
def fix(run_id):
    conn = get_db()
    _get_run(run_id)
    mode = request.form.get("mode", "selected")
    if mode == "one":
        ids, method = [request.form.get("finding_id", type=int)], "manual"
    elif mode == "high":
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM review_findings WHERE run_id=? AND status='pending' AND confidence='high' "
            "AND suggested_value IS NOT NULL", (run_id,))]
        method = "bulk"
    else:
        ids, method = request.form.getlist("finding_ids", type=int), "bulk"
    try:
        n = fixer.apply_fixes(conn, run_id, [i for i in ids if i], method, current_actor())
        flash(f"{n}건을 수정해 새 버전 파일을 만들었습니다." if n else "수정할 항목이 없습니다(제안 값이 있는 대기 항목만 수정됩니다).",
              "ok" if n else "error")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("reviews.detail", run_id=run_id, **{k: v for k, v in request.args.items()}))


@bp.route("/reviews/<int:run_id>/skip", methods=["POST"])
def skip(run_id):
    ids = request.form.getlist("finding_ids", type=int) or [request.form.get("finding_id", type=int)]
    n = fixer.skip(get_db(), run_id, [i for i in ids if i], current_actor())
    flash(f"{n}건을 건너뛰었습니다.", "ok")
    return redirect(url_for("reviews.detail", run_id=run_id))


@bp.route("/reviews/<int:run_id>/reopen/<int:fid>", methods=["POST"])
def reopen(run_id, fid):
    fixer.reopen(get_db(), run_id, fid, current_actor())
    return redirect(url_for("reviews.detail", run_id=run_id))


@bp.route("/reviews/<int:run_id>/revert/<int:hid>", methods=["POST"])
def revert(run_id, hid):
    try:
        fixer.revert(get_db(), hid, current_actor())
        flash("해당 항목을 되돌리고 새 버전 파일을 만들었습니다.", "ok")
    except ValueError as e:
        flash(str(e), "error")
    return redirect(url_for("reviews.detail", run_id=run_id))


@bp.route("/reviews/<int:run_id>/auto", methods=["POST"])
def auto(run_id):
    n = fixer.auto_fix(get_db(), run_id)
    flash(f"자동 수정 {n}건 반영(안전 조건 통과 항목만)." if n else "자동 수정 대상이 없습니다(설정의 수정 모드·적용 범위·안전 조건 확인).",
          "ok")
    return redirect(url_for("reviews.detail", run_id=run_id))


@bp.route("/reviews/<int:run_id>/download/<kind>")
def download(run_id, kind):
    conn = get_db()
    run = _get_run(run_id)
    if kind == "revised":
        if not run["current_revised_path"]:
            abort(404)
        path = from_rel(run["current_revised_path"])
        name = path.name
    elif kind == "report":
        path = report_xlsx.build(conn, run_id)
        name = f"검수리포트_{run['run_code']}.xlsx"
    else:
        abort(404)
    audit_service.log(conn, current_actor(), "REPORT_DOWNLOAD" if kind == "report" else "FILE_DOWNLOAD", "review_run", run_id,
                      {"kind": kind, "file": name})
    return send_file(path, as_attachment=True, download_name=name)
