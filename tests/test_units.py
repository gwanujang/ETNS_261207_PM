import sqlite3

try:
    import psycopg
    DB_ERRORS = (sqlite3.DatabaseError, psycopg.DatabaseError)
except ImportError:
    DB_ERRORS = (sqlite3.DatabaseError,)
from datetime import date, datetime, timedelta

import pytest

from app.services import esrm_service, notify, privacy, tracker
from app.services.fixing import safety
from app.services.inspection import engine
from app.services.inspection.document import parse_workbook
from app.services.ruleset import versions
from config.settings import BASE_DIR, from_rel, to_rel


# ── 단계 판정 ────────────────────────────────────────────
@pytest.mark.parametrize("item, expected", [
    ({"proposed_date": "2026-09-01"}, "detected"),
    ({"proposed_date": "2026-09-01", "committee_passed_date": "2026-11-01"}, "candidate"),
    ({"plenary_passed_date": "2026-12-01"}, "passed"),
    ({"plenary_passed_date": "2026-12-01", "promulgation_date": "2026-12-05", "effective_date": "2027-01-01"}, "passed"),
    ({"promulgation_date": "2026-12-05", "effective_date": "2027-01-01", "tax_year": 2027}, "confirmed"),
    ({"promulgation_date": "2026-12-05", "effective_date": "2026-12-06", "tax_year": 2026}, "effective"),
    ({"proposed_date": "2026-09-01", "status": "임기만료폐기"}, "closed"),
])
def test_classify(item, expected):
    stage, _dates, _hold = tracker.classify(item, date(2026, 12, 7))
    assert stage == expected


def test_classify_hold_reason_when_tax_year_missing():
    _s, _d, hold = tracker.classify({"plenary_passed_date": "2026-12-01", "promulgation_date": "2026-12-05",
                                     "effective_date": "2027-01-01"}, date(2026, 12, 7))
    assert hold and "귀속연도" in hold


def test_notification_dedup(conn):
    item_id = conn.execute("INSERT INTO amendment_items(item_key, stage, created_at, updated_at) "
                           "VALUES ('X-1','detected','2026','2026')").lastrowid
    notify.send(conn, "stage_change", "t", item_id=item_id, to_stage="passed")
    notify.send(conn, "stage_change", "t", item_id=item_id, to_stage="passed")
    assert conn.execute("SELECT COUNT(*) FROM notifications WHERE item_id=?", (item_id,)).fetchone()[0] == 1


# ── 검수 엔진 ────────────────────────────────────────────
def _evaluate(conn, path, tax_year=2026):
    v = versions.active_version(conn, tax_year)
    params, meta, rv = versions.load_snapshot(conn, v["id"])
    doc = parse_workbook(path, tax_year)
    return engine.evaluate(doc, params, meta, rv, engine.rules_meta(conn),
                           prior_params=versions.prior_active_params(conn, tax_year), other_dependents={})


def test_all_20_rules_fire_and_deterministic(conn, sample_xlsx):
    p = sample_xlsx["연말정산_C001_2026.xlsx"]
    a = _evaluate(conn, p)
    b = _evaluate(conn, p)
    assert engine.result_hash(a) == engine.result_hash(b)
    assert {f["rule_id"] for f in a} == {f"YE-{i:02d}" for i in range(1, 21)}
    for f in a:
        assert f["sheet"] and f["cell"] and f["description"]


def test_suggestion_withheld_or_confidence_capped_for_sample(conn, sample_xlsx):
    findings = _evaluate(conn, sample_xlsx["연말정산_C001_2026.xlsx"])
    for f in findings:
        if f.get("is_sample"):
            assert f["score"] <= 0.69 and f["grade"] != "high", f


# ── 자동 수정 안전장치 ───────────────────────────────────
BASE_F = {"is_eligibility": 0, "auto_fixable": 1, "rule_id": "YE-10", "suggested": 100, "impact": 5000, "score": 0.95,
          "is_sample": False, "personal": False, "param_refs": []}
SET = {"auto_fix_rules": ["YE-10"], "auto_fix_amount_threshold": 100000, "auto_fix_min_confidence": 0.9,
       "recent_rule_protect_days": 30}


def test_safety_clean_case_has_no_reasons():
    assert safety.exclusion_reasons(dict(BASE_F), SET, {"changed_at": {}}) == []


@pytest.mark.parametrize("patch, reason", [
    ({"is_eligibility": 1}, "eligibility"), ({"impact": 200000}, "high_amount"), ({"score": 0.8}, "low_confidence"),
    ({"suggested": None}, "no_suggestion"), ({"is_sample": True}, "sample_param"), ({"rule_id": "YE-11"}, "not_in_scope"),
    ({"auto_fixable": 0}, "not_auto_rule"), ({"impact": None}, "no_amount"), ({"personal": True}, "personal"),
])
def test_safety_exclusions(patch, reason):
    assert reason in safety.exclusion_reasons(dict(BASE_F, **patch), SET, {"changed_at": {}})


def test_safety_recent_rule():
    recent = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")
    assert "recent_rule" in safety.exclusion_reasons(dict(BASE_F), SET, {"changed_at": {"YE-10": recent}})


# ── ESRM 개인정보 차단 ───────────────────────────────────
def test_esrm_rejects_pii_and_unknown_fields(conn):
    req = conn.execute("SELECT request_no FROM esrm_mock_requests LIMIT 1").fetchone()[0]
    assert esrm_service.record(conn, req, "INSPECTION_REQUESTED", {"note": "900101-1234567"}) is None
    assert esrm_service.record(conn, req, "INSPECTION_REQUESTED", {"employee_name": "홍길동"}) is None
    assert conn.execute("SELECT COUNT(*) FROM esrm_outbox WHERE status='rejected'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM esrm_outbox WHERE payload LIKE '%1234567%'").fetchone()[0] == 0


def test_privacy_masking():
    assert "1234567" not in privacy.mask_rrn("900101-1234567")
    assert privacy.find_pii("주민 900101-1234567")
    assert privacy.pii_hash("900101-1234567") == privacy.pii_hash("9001011234567")
    # 자릿수가 틀린 주민등록번호(형식 오류 셀)도 가린다
    assert "123456" not in privacy.mask_text("850101-123456")[6:]
    from app.services.inspection.explainer import fmt_value
    assert fmt_value(2025, "tax_year") == "2025" and fmt_value(1500000) == "1,500,000"


# ── 감사 로그·기준 불변 ──────────────────────────────────
def test_audit_append_only(conn):
    from app.services import audit
    audit.log(conn, "t", "X", "test", 1, commit=True)
    with pytest.raises(DB_ERRORS):
        conn.execute("UPDATE audit_logs SET actor='y'")
    conn.rollback()
    with pytest.raises(DB_ERRORS):
        conn.execute("DELETE FROM audit_logs")


def test_active_params_immutable(conn):
    v = versions.active_version(conn, 2026)
    with pytest.raises(DB_ERRORS):
        conn.execute("UPDATE rule_params SET value='1' WHERE rule_set_version_id=?", (v["id"],))


# ── 경로 처리(공백·괄호 포함 폴더) ───────────────────────
def test_paths_with_spaces_and_parens():
    p = BASE_DIR / "storage" / "doc_000001" / "original" / "original.xlsx"
    rel = to_rel(p)
    assert not rel.startswith("/") and from_rel(rel) == p.resolve()
    with pytest.raises(ValueError):
        from_rel("../outside.txt")


# ── 권한·보안 ─────────────────────────────────────────────
def test_operator_cannot_use_admin_pages(operator):
    for url in ("/settings", "/regression", "/audit"):
        assert operator.get(url).status_code == 403, url
    assert operator.post("/rulesets/version/1/rollback", data={"_csrf": operator.tok}).status_code == 403
    assert operator.get("/rules").status_code == 403                 # 기준 DB 운영은 운영 권한
    assert operator.get("/proposals/").status_code == 200            # 변경안 확인은 담당자 누구나(내부 결재 끔)
    assert operator.get("/work").status_code == 200


def test_approval_setting_restricts_decisions(operator, conn):
    from app.services import settings_service
    settings_service.set_value(conn, "approval_required", True)
    conn.commit()
    assert operator.get("/proposals/").status_code == 403            # 내부 결재 중: 운영 권한자만
    assert operator.post("/api/docs/1/reopen", json={"reason": "x"}, headers={"X-CSRF-Token": operator.tok}).status_code == 403


def test_login_required(app):
    r = app.test_client().get("/inspections/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_csrf_required(admin):
    assert admin.post("/amendments/collect", data={}).status_code == 400


def test_admin_seed_login_and_short_password(app):
    c = app.test_client()
    from tests.conftest import login
    tok = login(c, "admin", "1234")
    assert c.get("/work").status_code == 200  # 비밀번호 변경 강제 없음
    r = c.post("/password", data={"current": "1234", "new": "abc", "new2": "abc", "_csrf": tok}, follow_redirects=True)
    assert "4자 이상" in r.data.decode()
    r = c.post("/password", data={"current": "1234", "new": "abcd", "new2": "abcd", "_csrf": tok})
    assert r.status_code == 302
