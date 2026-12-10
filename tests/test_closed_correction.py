"""마감 문서 정정 검토: 기준이 여러 번 바뀌어도 하나로 묶이고, 문서를 열면 원인 개정과 함께 바뀌는 칸(사라지는 지적 포함)이 먼저 보인다."""
from app.services import demo_samples, impact, issues, resume, workspace
from app.services.ruleset import apply as applier, regression, versions


def _closed(conn):
    return dict(conn.execute("SELECT * FROM documents WHERE client_code='C004' AND tax_year=2026").fetchone())


def _apply(conn, changes, note):
    active = versions.active_version(conn, 2026)
    vid, _ = versions.create_version(conn, 2026, "manual", active["id"], changes, approved_by="관리자", note=note)
    res = applier.finalize(conn, vid, [c["case_key"] for c in regression.cases_for(conn, 2026)], "관리자", method="rollback")
    assert res["status"] == "applied", res
    conn.commit()
    return vid


def _open_corr(conn, doc_id):
    return conn.execute("SELECT * FROM issues WHERE document_id=? AND rule_id=? AND status IN ('open','in_review','admin_review')",
                        (doc_id, issues.CORRECTION_RULE)).fetchall()


def test_closed_document_corrections_collapse_and_preview(admin, conn):
    demo_samples.apply(conn, demo_samples.plan(conn))
    conn.commit()
    d = _closed(conn)
    assert d["closed_at"]
    # ① 소득요건 한도 상향 → 마감 결과에서 지적 하나가 사라진다 → 정정 검토 1건
    _apply(conn, [{"rule_id": "YE-01", "param_key": "dep_income_limit", "value": 1500000}], "소득요건 상향")
    assert len(_open_corr(conn, d["id"])) == 1
    # ② 이 문서와 무관한 기준 변경(장애인 추가공제)이 이어져도 정정 검토가 늘지 않는다
    for amt in (2500000, 2000000, 2500000):
        _apply(conn, [{"rule_id": "YE-17", "param_key": "additional_amounts",
                       "value": {"senior": 1000000, "disabled": amt, "woman": 500000, "single_parent": 1000000}}], "장애인")
    assert len(_open_corr(conn, d["id"])) == 1
    assert len(resume.review_issue_ids(conn, d["id"])) == 1
    # ③ 문서를 열면: 사라지는 지적(YE-01)이 '기준 변경'으로, 원인은 소득요건 변경(장애인 아님)
    st = workspace.state(conn, d, "담당자")
    conn.commit()
    pv = st["correction_preview"]
    assert pv and pv["items"]
    ye01 = [i for i in pv["items"] if i["rule_id"] == "YE-01"]
    assert ye01 and ye01[0]["rule_change"]["kind"] == "removed" and ye01[0]["rule_change"]["root"]
    assert all("장애인" not in (i["rule_change"]["title"] or "") for i in pv["items"])
    assert len([c for c in st["corrections"] if c["status"] in issues.UNFINISHED]) == 1
    # 대체된(닫힌) 정정 검토는 오류 해결 현황에 세지 않는다
    corr_rows = conn.execute("SELECT COUNT(*) FROM issues WHERE document_id=? AND rule_id=?", (d["id"], issues.CORRECTION_RULE)).fetchone()[0]
    assert st["progress"]["doc_level_left"] == 1 and st["progress"]["resolved"] == 0 and corr_rows >= 1


def test_old_stacked_corrections_collapse_on_open(admin, conn):
    demo_samples.apply(conn, demo_samples.plan(conn))
    conn.commit()
    d = _closed(conn)
    _apply(conn, [{"rule_id": "YE-01", "param_key": "dep_income_limit", "value": 1500000}], "소득요건 상향")
    # 예전 방식으로 쌓인 정정 검토 흉내
    v = versions.active_version(conn, 2026)
    for n in range(3):
        impact.create_correction(conn, d, dict(v, label=f"{v['label']}-old{n}"), {"added": [], "removed": [{"rule_id": "YE-01", "cell": "I6"}],
                                                                                 "changed": [], "impact_delta": 0}, ["YE-01"], "system")
    conn.commit()
    workspace.state(conn, d, "담당자")
    conn.commit()
    assert len(_open_corr(conn, d["id"])) == 1
