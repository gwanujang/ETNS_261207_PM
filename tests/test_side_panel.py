"""우측 하단 [기준 · 할 일] 패널: 헤더 [할 일] 버튼 대신, 지금 자료에서 알아야 할 세법 기준을 정리해 보여 준다."""
from app.services import notify, rule_brief
from tests.test_demo_scenario import _state
from tests.test_work import _upload


def test_panel_replaces_header_todo_and_shows_document_rules(operator, conn, sample_xlsx):
    doc_id = _upload(operator, conn, sample_xlsx)
    _state(operator, doc_id)                                       # 이슈 생성
    html = operator.get(f"/work/{doc_id}").get_data(as_text=True)
    assert 'id="dockBtn"' in html and 'class="todo-btn' not in html  # 헤더 버튼 없음, 우측 하단 하나
    assert "이 문서에서 알아야 할 세법 기준" in html and "적용 기준 TY2026" in html
    d = dict(conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone())
    b = rule_brief.for_document(conn, d)
    top = (b["rules"] or b["checks"])[0]
    assert top["open"] > 0 and top["name"] in html                  # 남은 오류가 많은 기준부터
    assert all(not r["source_ref"].startswith("MVP") for r in b["rules"])   # 양식·계산 점검은 따로
    assert all(r["rule_id"] for r in b["rules"])
    home = operator.get("/work").get_data(as_text=True)
    assert "진행 중인 개정" in home and "문서를 열면 그 문서에서 걸린 기준만" in home


def test_value_formatting():
    assert rule_brief.fmt("dep_income_limit", 1500000, "원") == "150만원"
    assert rule_brief.fmt("rates", {"INS": 0.12}, "비율") == "보험료 12%"
    assert rule_brief.fmt("caps", {"EDU": 450000}, "원") == "교육비 45만원"
    assert rule_brief.fmt("tax_rate_brackets", [{"base": 0}, {"base": 1}], "") == "구간 2개"
    assert rule_brief.fmt("child_credit_amounts", {"1": 250000}, "원(자녀 수별)") == "1명 25만원"


def test_new_auto_applied_pops_up_until_acknowledged(operator, conn):
    """들어오자마자 우측 하단 알림으로 보이고, [확인했습니다]를 누르면 다시 뜨지 않는다."""
    notify.send(conn, "auto_applied", "기준 자동 반영 - 사후 확인 요청(24시간 내)", "변경안이 자동 반영되었습니다.", link="/rulesets/2026")
    conn.commit()
    html = operator.get("/news").get_data(as_text=True)
    assert 'id="autoNew"' in html and 'id="autoToast"' in html and "바뀐 할 일 보기" in html
    upto = notify.toasts(conn, dict(conn.execute("SELECT * FROM users WHERE username='operator'").fetchone()),
                         kind="auto_applied", pref=notify.AUTO_PREF)["max_id"]
    operator.post("/notifications/dismiss-toasts", data={"_csrf": operator.tok, "upto": str(upto), "kind": "auto_applied"})
    html = operator.get("/news").get_data(as_text=True)
    assert 'id="autoNew"' not in html and 'id="autoToast"' not in html
