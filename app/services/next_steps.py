"""첫 화면 맨 위 '지금 할 일': 로그인하자마자 무엇부터 할지 1·2·3으로 보여 준다.

순서: 회신 기한 지남 → 회신 도착 → 세법 변경 재검토 → 기준 확인 필요 → 시작 안 한 새 요청 → 관리자 검토 → 남은 오류 → 검수 전.
급한 순서 목록(resume.urgent)·기준 확인(admin_home.standards)·요청 목록을 합칠 뿐 판정은 하지 않는다.
"""
from app.services import documents

DOC_TEXT = {
    "overdue": ("회신 기한 지남", "기한이 지난 요청이 있습니다. 다시 연락하거나 요청을 정리하세요.", "요청 확인하기"),
    "replied": ("회신 도착", "받은 회신을 값에 반영하세요.", "회신 반영하기"),
    "review": ("세법 변경 재검토", "기준이 바뀌어 다시 봐야 할 항목이 있습니다.", "재검토하기"),
    "admin": ("관리자 검토 요청", "판단을 넘긴 항목이 있습니다. 예외로 처리하거나 돌려보내세요.", "검토하기"),
    "todo": ("남은 오류", "이어서 검수하세요.", "이어서 검수"),
    "before": ("검수 전", "엑셀을 넣고 검사를 시작하세요.", "열기"),
}
ORDER = ["overdue", "replied", "review", "standard", "start", "admin", "todo", "before"]


def new_requests(conn, reqs):
    """아직 문서가 없는 검수 요청(시작 전) → [{request_no, label}]"""
    out = []
    for r in reqs:
        ty = documents.request_tax_year(r)
        if documents.request_kind(r) == "inspect" and not documents.document_for(conn, r["client_code"], ty):
            out.append({"request_no": r["request_no"], "label": f"{r['client_name']} · {ty} {r['request_type']}"})
    return out


def build(conn, urgent_items, standards, reqs, limit=3):
    """→ (상위 limit개, 전체 수). 항목: {key, tag, title, detail, link, cta}"""
    out = []
    for d in urgent_items:
        k = d["top"]["key"]
        tag, why, cta = DOC_TEXT[k]
        name = d.get("client_name") or d["client_code"]
        out.append({"key": k, "tag": tag, "title": f"{name} · {d['tax_year']} {d.get('request_type') or '연말정산'}",
                    "detail": f"{d['top']['detail']} · {why}", "link": d["link"], "cta": cta})
    for s in standards:
        out.append({"key": "standard", "tag": "기준 확인 필요", "title": s["title"].split(": ", 1)[-1],
                    "detail": (s.get("sub") or "") + " · 확인하면 해당 기준이 반영됩니다.", "link": s["link"], "cta": "기준 확인하기"})
    for r in reqs:
        if documents.request_kind(r) != "inspect" or documents.document_for(conn, r["client_code"], documents.request_tax_year(r)):
            continue
        out.append({"key": "start", "tag": "새 요청", "title": f"{r['client_name']} · {documents.request_tax_year(r)} {r['request_type']}",
                    "detail": f"{r['request_no']} 요청을 아직 시작하지 않았습니다. 엑셀을 올리거나 빈 양식으로 시작하세요.",
                    "link": f"/work?req={r['request_no']}#new", "cta": "검수 시작하기"})
    out.sort(key=lambda x: ORDER.index(x["key"]))       # 같은 단계 안에서는 들어온 순서(급한 순서) 유지
    return out[:limit], len(out)
