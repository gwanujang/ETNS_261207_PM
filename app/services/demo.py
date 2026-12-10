"""시연 도우미(샘플 모드 전용): 시연용 가상 개정 두 건을 리허설 전 상태로 되돌린다.

  · SAMPLE-2216500 장애인 추가공제 상향: 부칙에 적용 귀속연도가 명시된 확정 개정 → 수집되면 자동 반영되는 예
  · SAMPLE-2215000 자녀세액공제 상향: 적용 귀속연도 확인이 필요한 개정 → 담당자가 확인·회귀 테스트·승인하는 예

지우지 않고 기록을 남기는 방식:
  1. 시연 개정으로 바뀐 기준 값이 지금 활성 기준에 남아 있으면, 반영 전 값으로 되돌린 새 기준 버전을 만든다(회귀 테스트·재검수 포함)
  2. 반영 전 변경안은 반려
  3. 리허설한 개정 항목·원천 이벤트는 키 뒤에 '-리허설N'을 붙이고 '종료'로 돌려 기록만 남긴다
  4. 시연 문서도 처음처럼: 가나상사 시연 파일은 원본 값으로(없으면 넣기), 사아유통은 변경 전 기준으로 검사한 뒤 다시 마감
→ 다음에 [지금 확인]을 누르면 같은 가상 개정이 처음처럼 다시 잡힌다.
"""
from app.db import now_str, one, rows
from app.services import audit
from app.services.ruleset import proposals, versions

ITEM_KEY = "SAMPLE-2215000"            # 확인이 필요한 개정(설정 화면 상태 표시 기준)
AUTO_ITEM_KEY = "SAMPLE-2216500"       # 자동 반영되는 개정
DEMO_ITEMS = {ITEM_KEY: ("SAMPLE-2215000", "SAMPLE-LAW-22015"),
              AUTO_ITEM_KEY: ("SAMPLE-2216500", "SAMPLE-LAW-22016")}
SOURCE_KEYS = DEMO_ITEMS[ITEM_KEY]


def amendment_state(conn):
    """→ 'ready'(수집 전) | 'collected'(수집됨, 반영 전) | 'applied'(기준 반영됨) — 확인이 필요한 시연 개정 기준."""
    item = one(conn, "SELECT id FROM amendment_items WHERE item_key=?", (ITEM_KEY,))
    if item is None:
        return "ready"
    for p in rows(conn, "SELECT * FROM rule_change_proposals WHERE item_id=?", (item["id"],)):
        active = versions.active_version(conn, p["tax_year"])
        if p["result_version_id"] and active and active["id"] == p["result_version_id"]:
            return "applied"
    return "collected"


def reset_documents(conn, actor):
    """시연 문서를 처음 상태로. → 한 일 목록"""
    from app.services import demo_samples, documents, impact, workspace
    from app.services.fixing import fixer
    from app.services.inspection import engine
    done = []
    # 가나상사 시연 파일(장애인·자녀 공제 대상): 리허설 중 고친 값을 원본으로 되돌린다(새 판으로, 이력은 남김)
    f = demo_samples.DEMO_C001
    d = one(conn, "SELECT * FROM documents WHERE original_name=? ORDER BY id DESC LIMIT 1", (f.name,))
    if not d:
        demo_samples.apply(conn, [("c001_2026", "", None)])
        done.append("가나상사 2026 시연 파일을 넣음")
    else:
        if d["closed_at"]:
            impact.reopen_document(conn, d, actor, "시연 초기화")
            d = one(conn, "SELECT * FROM documents WHERE id=?", (d["id"],))
        r = documents.add_version(conn, d, f.name, f.read_bytes(), actor)
        if r["status"] == "added":
            workspace.recheck(conn, d, actor)
            done.append(f"가나상사 시연 문서 #{d['id']}를 원본 값으로 되돌림({r['version']}판)")
    # 사아유통: 마감 문서 정정 검토 예시 → 변경 전(2026 첫) 기준으로 검사한 결과로 다시 마감
    c4 = one(conn, "SELECT * FROM documents WHERE client_code='C004' AND tax_year=2026 ORDER BY id LIMIT 1")
    first = one(conn, "SELECT * FROM rule_set_versions WHERE tax_year=2026 ORDER BY id LIMIT 1")
    if c4 and first and not c4["closed_at"]:
        engine.run_inspection(conn, c4["id"], actor, version_id=first["id"], record_esrm=False)
        impact.close_document(conn, c4, actor, force=True)
        done.append(f"사아유통 문서 #{c4['id']}를 변경 전 기준 검사 결과로 다시 마감")
    return done


def reset_amendment(conn, actor):
    """→ 한 일 목록(문장). 이미 처음 상태면 빈 목록."""
    items = [i for i in (one(conn, "SELECT * FROM amendment_items WHERE item_key=?", (k,)) for k in DEMO_ITEMS) if i]
    done, applied = [], []
    for item in items:
        for p in rows(conn, "SELECT * FROM rule_change_proposals WHERE item_id=? ORDER BY id", (item["id"],)):
            if p["status"] == "applied":
                applied.append(p)
            elif p["status"] in ("draft", "blocked", "testing"):
                conn.execute("UPDATE rule_change_proposals SET status='draft' WHERE id=?", (p["id"],))
                proposals.reject(conn, p["id"], actor, "시연 리허설 초기화")
                done.append(f"변경안 #{p['id']} 반려")
    for ty, vals in proposals.restore_values(applied).items():
        res = proposals.revert_values(conn, ty, vals, actor, "시연 초기화: 시연 개정 반영 전 값으로")
        if res:
            done.append(f"기준을 {versions.get_version(conn, res['version_id'])['label']}(시연 개정 반영 전 값)로 되돌림")
    renamed = []
    for item in items:
        key = item["item_key"]
        n = conn.execute("SELECT COUNT(*) FROM amendment_items WHERE item_key LIKE ?", (key + "-리허설%",)).fetchone()[0] + 1
        suffix = f"-리허설{n}"
        for k in DEMO_ITEMS[key]:
            conn.execute("UPDATE law_raw_events SET source_key=? WHERE source_key=?", (k + suffix, k))
        conn.execute("UPDATE amendment_items SET item_key=?, bill_no=?, stage='closed', closed_reason=?, updated_at=? WHERE id=?",
                     (key + suffix, key + suffix, "시연 리허설 기록(초기화)", now_str(), item["id"]))
        renamed.append(key + suffix)
        done.append(f"리허설 기록은 {key + suffix}(종료)로 보관")
    done += reset_documents(conn, actor)
    if not done:
        return []
    from app.services import notify
    notify.seen_all(conn)
    done.append("이전 세법 소식·자동 반영 알림은 본 것으로 처리(다음 [지금 확인]부터 새 소식으로 뜸)")
    audit.log(conn, actor, "DEMO_AMENDMENT_RESET", "amendment_item", ",".join(str(i["id"]) for i in items),
              {"renamed_to": renamed, "done": done})
    return done
