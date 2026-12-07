"""기준 DB: 룰·파라미터, 버전 이력·diff·롤백, 샘플값 검증, 회귀 케이스."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from app.blueprints.auth import actor, admin_required
from app.db import get_db, loads, one, rows
from app.services import reinspect
from app.services.ruleset import apply as applier
from app.services.ruleset import proposals, versions

bp = Blueprint("rules", __name__)


@bp.before_request
def _admin_only():
    """v2.1: 관리 메뉴(변경안 승인·기준 DB)는 관리자 전용."""
    from flask import abort, g
    if g.get("user") is not None and g.user["role"] != "admin":
        abort(403)



def _year():
    conn = get_db()
    years = versions.tax_years(conn)
    try:
        y = int(request.args.get("tax_year") or (years[0] if years else 0))
    except ValueError:
        y = years[0]
    return y, years


@bp.route("/rules")
def index():
    conn = get_db()
    year, years = _year()
    v = versions.active_version(conn, year)
    params = versions.param_rows(conn, v["id"]) if v else []
    by_rule = {}
    for p in params:
        p["value_obj"] = loads(p["value"])
        by_rule.setdefault(p["rule_id"], []).append(p)
    rules = rows(conn, "SELECT * FROM rules ORDER BY rule_id")
    _, _, rv = versions.load_snapshot(conn, v["id"]) if v else ({}, {}, {})
    sample_params = sum(1 for p in params if p["is_sample"])
    return render_template("rules.html", rules=rules, by_rule=by_rule, version=v, year=year, years=years, rv=rv,
                           sample_only=request.args.get("sample") == "1", sample_params=sample_params)


@bp.route("/rules/<rule_id>")
def detail(rule_id):
    conn = get_db()
    r = one(conn, "SELECT * FROM rules WHERE rule_id=?", (rule_id,))
    if not r:
        abort(404)
    hist = rows(conn, "SELECT p.*, v.label, v.status AS vstatus, v.activated_at, v.tax_year FROM rule_params p "
                      "JOIN rule_set_versions v ON v.id=p.rule_set_version_id WHERE p.rule_id=? ORDER BY v.tax_year DESC, v.version_no DESC, p.param_key",
                      (rule_id,))
    for h in hist:
        h["value_obj"] = loads(h["value"])
    cases = rows(conn, "SELECT * FROM regression_cases WHERE rule_id=? ORDER BY case_key", (rule_id,))
    return render_template("rule_detail.html", r=r, hist=hist, cases=cases)


@bp.route("/rules/verify", methods=["POST"])
@admin_required
def verify():
    """샘플값 검증 처리: 선택 파라미터로 검증 변경안 생성(공식 출처 입력 후 승인 → 새 버전)."""
    conn = get_db()
    year = int(request.form["tax_year"])
    picks = [tuple(x.split("|", 1)) for x in request.form.getlist("param")]
    if not picks:
        flash("검증할 파라미터를 선택하세요.", "error")
        return redirect(url_for("rules.index", tax_year=year))
    pid = proposals.create_verification(conn, year, picks, actor(), note="샘플값 검증")
    conn.commit()
    return redirect(url_for("proposals.detail", pid=pid))


@bp.route("/rulesets/<int:tax_year>")
def versions_page(tax_year):
    conn = get_db()
    vs = versions.list_versions(conn, tax_year)
    if not vs:
        abort(404)
    a = request.args.get("a", type=int)
    b = request.args.get("b", type=int)
    if not b:
        b = vs[0]["id"]
    if not a and len(vs) > 1:
        a = vs[1]["id"]
    d = versions.diff(conn, a, b) if a and b else []
    replaced = versions.replaced_blocked_ids(conn)
    for v in vs:
        v["replaced"] = v["id"] in replaced
        v["regression"] = applier.last_regression(conn, v["id"])
        if v["regression"]:
            v["regression"]["failures_obj"] = loads(v["regression"]["failures"], [])
        v["reinspect"] = reinspect.results_for_version(conn, v["id"])
    return render_template("rulesets.html", vs=vs, tax_year=tax_year, a=a, b=b, diff=d, years=versions.tax_years(conn))


@bp.route("/rulesets/version/<int:version_id>/rollback", methods=["POST"])
@admin_required
def rollback(version_id):
    conn = get_db()
    v = versions.get_version(conn, version_id)
    try:
        result = applier.rollback(conn, version_id, actor())
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("rules.versions_page", tax_year=v["tax_year"]))
    conn.commit()
    if result["status"] == "applied":
        flash(f"롤백 완료(새 버전 생성). 영향 문서 재검수 {result['reinspect']['documents']}건", "ok")
    else:
        flash("롤백 버전이 회귀 테스트에서 차단되었습니다. 의도된 변경이면 실패 케이스를 표시하고 다시 테스트하세요.", "error")
    return redirect(url_for("rules.versions_page", tax_year=v["tax_year"]))


@bp.route("/rulesets/version/<int:version_id>/retest", methods=["POST"])
@admin_required
def retest(version_id):
    conn = get_db()
    v = versions.get_version(conn, version_id)
    try:
        result = applier.retest(conn, version_id, request.form.getlist("expected"), actor())
    except ValueError as e:
        flash(str(e), "error")
        return redirect(url_for("rules.versions_page", tax_year=v["tax_year"]))
    conn.commit()
    flash("다시 테스트: " + ("통과 → 반영 완료" if result["status"] == "applied" else "실패(차단 유지)"),
          "ok" if result["status"] == "applied" else "error")
    return redirect(url_for("rules.versions_page", tax_year=v["tax_year"]))


@bp.route("/regression")
@admin_required
def regression_page():
    conn = get_db()
    cases = rows(conn, "SELECT * FROM regression_cases ORDER BY tax_year DESC, case_key")
    runs = rows(conn, "SELECT r.*, v.label FROM regression_runs r JOIN rule_set_versions v ON v.id=r.candidate_version_id ORDER BY r.id DESC LIMIT 30")
    for r in runs:
        r["failures_obj"] = loads(r["failures"], [])
    return render_template("regression.html", cases=cases, runs=runs)
