"""시연 흐름: ① 확정 법령 자동 반영 알림(반영 취소 가능) ② 확인이 필요한 개정(회귀 테스트 → 승인) ③ 바뀐 기준 때문에 다시 볼 일이 급한 순서 맨 위에."""
import json

from app.services import demo_samples, notify, resume, workspace
from app.services.ruleset import proposals, regression, versions


def _u(conn, name):
    return dict(conn.execute("SELECT * FROM users WHERE username=?", (name,)).fetchone())


def _doc(conn):
    return dict(conn.execute("SELECT * FROM documents WHERE client_code='C001' AND tax_year=2026").fetchone())


def test_demo_flow(admin, operator, conn):
    demo_samples.apply(conn, demo_samples.plan(conn))
    conn.commit()
    doc = _doc(conn)
    st = workspace.state(conn, doc, "담당자")
    conn.commit()
    first = {f["rule_id"] for f in st["findings"]}
    print("\n처음 지적", len(st["findings"]), sorted(first))
    assert {"YE-08", "YE-01"} <= first and "YE-20" not in first and st["rule_change"] is None

    # ① 수집 → 장애인 추가공제(부칙에 귀속연도 명시)는 자동 반영, 자녀세액공제는 확인 대기
    operator.post("/amendments/collect", data={"_csrf": operator.tok})
    conn.commit()
    auto = conn.execute("SELECT * FROM amendment_items WHERE item_key='SAMPLE-2216500'").fetchone()
    child = conn.execute("SELECT * FROM amendment_items WHERE item_key='SAMPLE-2215000'").fetchone()
    pa = conn.execute("SELECT * FROM rule_change_proposals WHERE item_id=?", (auto["id"],)).fetchone()
    assert auto["stage"] in ("confirmed", "effective") and pa["status"] == "applied"
    assert child["hold_reason"] and "귀속연도" in child["hold_reason"]
    op = _u(conn, "operator")
    toast = notify.toasts(conn, op, kind="auto_applied", pref=notify.AUTO_PREF)["items"]
    assert toast and "장애인 추가공제" in toast[0]["title"]
    html = operator.get("/work").get_data(as_text=True)
    from app.services.ruleset import versions as _v
    assert 'id="autoToast"' in html and "자동 반영으로 추가" in html and "장애인 추가공제 금액 상향" in html

    # ③ 문서: 기준 변경 표시가 붙은 지적(장애인 공제 대상 2명)
    st = workspace.state(conn, doc, "담당자")
    conn.commit()
    rc = st["rule_change"]
    print("자동 반영 후", rc, sorted({f["rule_id"] for f in st["findings"] if f.get("rule_change")}))
    assert rc and rc["count"] >= 2 and rc["employees"] == 2 and "장애인" in rc["title"]
    top = resume.urgent(conn, op)[0][0]
    conn.commit()
    assert top["id"] == doc["id"] and top["top"]["key"] == "review" and top["top"]["change"]["auto"]

    # 반영 취소(담당자, 사유 필수) → 반영 전 기준으로, 기준 확인 필요에 다시 올라감
    r = operator.post(f"/proposals/{pa['id']}/undo", data={"_csrf": operator.tok, "reason": ""}, follow_redirects=True)
    assert "사유" in r.get_data(as_text=True)
    r = operator.post(f"/proposals/{pa['id']}/undo", data={"_csrf": operator.tok, "reason": "부칙 재확인"}, follow_redirects=True)
    assert "반영을 취소했습니다" in r.get_data(as_text=True)
    params, _, _ = versions.load_snapshot(conn, versions.active_version(conn, 2026)["id"])
    assert params["YE-17"]["additional_amounts"]["disabled"] == 2000000
    assert "반영 취소" in conn.execute("SELECT hold_reason FROM amendment_items WHERE id=?", (auto["id"],)).fetchone()[0]

    # ② 자녀세액공제: 귀속연도 확인 → 회귀 테스트에서 멈춤 → 의도된 변경 표시 후 승인
    operator.post(f"/amendments/{child['id']}/tax-year", data={"_csrf": operator.tok, "tax_year": "2026"})
    conn.commit()
    pc = conn.execute("SELECT * FROM rule_change_proposals WHERE item_id=?", (child["id"],)).fetchone()
    assert pc["status"] == "blocked"
    form = {"_csrf": operator.tok, "action": "approve", "expected": [c["case_key"] for c in regression.cases_for(conn, 2026)]}
    for i, d in enumerate(json.loads(pc["diff"])):
        form.update({f"proposed_{i}": json.dumps(d["proposed"], ensure_ascii=False), f"include_{i}": "1" if d["include"] else "",
                     f"checked_{i}": "1", f"source_ref_{i}": d["source_ref"] or "x", f"source_url_{i}": ""})
    r = operator.post(f"/proposals/{pc['id']}/save", data=form, follow_redirects=True)
    assert "기준 반영 완료" in r.get_data(as_text=True)
    st = workspace.state(conn, doc, "담당자")
    conn.commit()
    print("자녀 반영 후", st["rule_change"])
    assert st["rule_change"] and "자녀" in st["rule_change"]["title"] and st["rule_change"]["employees"] == 3
    assert any(f["rule_id"] == "YE-20" and f.get("rule_change") for f in st["findings"])

    # ③ 마감 문서(사아유통): 결과는 그대로, 문서를 열면 새 기준으로 바뀌는 칸만 읽기 전용으로 먼저 보인다
    closed = conn.execute("SELECT * FROM documents WHERE client_code='C004' AND tax_year=2026").fetchone()
    assert closed["closed_at"]
    cs = workspace.state(conn, dict(closed), "담당자")
    conn.commit()
    pv = cs["correction_preview"]
    assert pv and "자녀" in pv["title"] and pv["count"] == len(pv["items"]) > 0
    assert all(i["preview"] and i["rule_change"] for i in pv["items"])
    assert not any(i.get("rule_change") for i in cs["findings"])      # 예전 카드는 기준 변경으로 표시하지 않는다


def test_demo_file_added_even_if_old_c001_doc_exists(admin, conn):
    """운영처럼 예전 가나상사 2026 문서가 이미 있어도, 시연 샘플 넣기는 장애인·자녀 시연 파일을 넣는다."""
    from app.services import documents
    old = (demo_samples.SAMPLE_XLSX_DIR / "연말정산_C001_2026.xlsx")
    documents.save_upload(conn, old.name, old.read_bytes(), "SR-2026-000101", 2026, "담당자")
    conn.commit()
    steps = demo_samples.plan(conn)
    assert any(k == "c001_2026" for k, *_ in steps)
    demo_samples.apply(conn, steps)
    conn.commit()
    assert conn.execute("SELECT 1 FROM documents WHERE original_name=?", (demo_samples.DEMO_C001.name,)).fetchone()
    assert not any(k == "c001_2026" for k, *_ in demo_samples.plan(conn))


def test_reset_restores_demo_documents(admin, operator, conn):
    """리허설에서 값을 고치고 사아유통 마감을 풀어도, 시연 초기화 → [지금 확인]이면 처음과 같은 화면이 된다."""
    from app.services import demo, impact
    from app.services.fixing import fixer
    from app.services.ruleset import apply as applier
    demo_samples.apply(conn, demo_samples.plan(conn))
    conn.commit()
    # 운영처럼: 사아유통 마감 뒤에 소득요건 한도가 이미 올라가 있다
    active = versions.active_version(conn, 2026)
    vid, _ = versions.create_version(conn, 2026, "manual", active["id"],
                                     [{"rule_id": "YE-01", "param_key": "dep_income_limit", "value": 1500000}], approved_by="관리자")
    applier.finalize(conn, vid, [c["case_key"] for c in regression.cases_for(conn, 2026)], "관리자", method="rollback")
    conn.commit()
    operator.post("/amendments/collect", data={"_csrf": operator.tok})
    conn.commit()
    doc = conn.execute("SELECT * FROM documents WHERE original_name=?", (demo_samples.DEMO_C001.name,)).fetchone()
    st = workspace.state(conn, dict(doc), "담당자")
    conn.commit()
    key = next(f["key"] for f in st["findings"] if f.get("rule_change") and f["suggested"] is not None)
    workspace.fix(conn, dict(doc), key, "담당자")
    c4 = dict(conn.execute("SELECT * FROM documents WHERE client_code='C004' AND tax_year=2026").fetchone())
    impact.reopen_document(conn, c4, "관리자", "리허설", rerun=True)
    conn.commit()

    done = demo.reset_amendment(conn, "관리자")
    conn.commit()
    print("\n초기화", done)
    assert conn.execute("SELECT closed_at FROM documents WHERE id=?", (c4["id"],)).fetchone()[0]
    operator.post("/amendments/collect", data={"_csrf": operator.tok})
    conn.commit()
    page = operator.get("/work").get_data(as_text=True)
    assert "자동 반영으로 추가" in page
    rc = workspace.state(conn, dict(doc), "담당자")["rule_change"]
    conn.commit()
    assert rc and "장애인" in rc["title"] and rc["count"] > 0
    apage = admin.get("/work").get_data(as_text=True)     # 사아유통 담당은 담당자2 → 관리자 화면에서 확인
    assert "마감 결과가 달라집니다" in apage and "장애인 추가공제 금액 상향'이 자동 반영되어" in apage
