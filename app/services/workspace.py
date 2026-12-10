"""작업 화면 엔진: 작업 사본(최신 수정본 파일)을 기준으로 실시간 검사·수정·건너뛰기·자동 수정.

- 작업 사본 = 최신 revision 파일(없으면 원본). 원본은 절대 바꾸지 않는다.
- 셀 수정·카드 수정·자동 수정·되돌리기는 모두 새 revision 파일 + change_log + 감사 로그로 남는다.
- 화면에 보이는 오류는 '고정된 기준 버전'(문서의 최근 검수 실행 버전)으로 매번 계산한다(룰 코드만, LLM 미사용).
- 새 기준 버전이 활성화되면 상단 알림 → [다시 검사]로 고정 버전을 최신으로 옮긴다.
"""
import copy
import re
import io
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from app.db import dumps, loads, now_str, one, rows
from app.services import audit, impact, documents, esrm_service, followup, issues, privacy, settings_service
from app.services.fixing import fixer, safety
from app.services.inspection import engine, explainer
from app.services.inspection.document import Document, Row, parse_workbook, to_number
from app.services.ruleset import versions
from config.settings import load_config


class WorkError(Exception):
    pass


def tpl():
    return load_config("xlsx_template")


def stages_cfg():
    return load_config("review_stages")


# ── 작업 사본 읽기 ─────────────────────────────────────────
_cache = {}


def load_current(conn, document):
    """→ (Document, 파일 경로, 버전 번호). 같은 파일은 다시 파싱하지 않는다."""
    path, ver = fixer.current_file(conn, document)
    key = (str(path), Path(path).stat().st_mtime_ns, document["tax_year"])
    doc = _cache.get(key)
    if doc is None:
        doc = parse_workbook(path, document["tax_year"])
        if len(_cache) > 32:
            _cache.clear()
        _cache[key] = doc
    return doc, path, ver


def _plain(v):
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def sheet_payload(doc):
    out = []
    for key, spec in tpl()["sheets"].items():
        cols = [{"key": ck, "title": title, "numeric": ck in spec.get("numeric", []),
                 "personal": ck in tpl()["personal_columns"], "required": ck in spec.get("required", [])}
                for ck, title in spec["columns"].items()]
        data = []
        for r in doc.rows(key):
            item = {"_row": r.row}
            for ck in spec["columns"]:
                item[ck] = _plain(r.values.get(ck))
            data.append(item)
        out.append({"key": key, "name": spec["name"], "columns": cols, "rows": data})
    return out


# ── 값 정규화(화면 입력 → 셀 값) ──────────────────────────
def coerce(sheet_key, col_key, value):
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if value == "":
            return None
    spec = tpl()["sheets"][sheet_key]
    if col_key in spec.get("numeric", []):
        n = to_number(value)
        return n if n is not None else value   # 숫자로 못 읽으면 그대로 둬서 형식 오류로 잡히게
    return value


# ── 평가 ─────────────────────────────────────────────────
def pinned_version(conn, document):
    run = engine.latest_run(conn, document["id"])
    if run:
        return versions.get_version(conn, run["rule_set_version_id"]), run
    return versions.active_version(conn, document["tax_year"]), None


def _stage(f):
    cfg = stages_cfg()
    by = cfg["by_sheet"].get(f["rule_id"])
    if by:
        return by.get(f["sheet_key"], 2)
    return cfg["rules"].get(f["rule_id"], 2)


def finding_key(f):
    return "|".join([f["rule_id"], f["sheet_key"], f["cell"], str(f["vars"].get("kind", "")), dumps(f["current"])])


def evaluate_doc(conn, document, doc, version_id):
    params, meta, rv = versions.load_snapshot(conn, version_id)
    return engine.evaluate(doc, params, meta, rv, engine.rules_meta(conn),
                           prior_params=versions.prior_active_params(conn, document["tax_year"]),
                           other_dependents=engine.other_dependents(conn, document["client_code"], document["tax_year"],
                                                                     document["id"])), meta


def _related_cols(f, letters):
    """같은 행의 관련 칸(원인 칸) → 열 키. 예: 부양가족 기본공제 오류의 원인인 총급여 칸."""
    inv = {v: k for k, v in (letters or {}).get(f["sheet_key"], {}).items()}
    out = []
    for ref in f.get("related") or []:
        m = re.match(r"^([A-Z]+)(\d+)$", str(ref))
        if m and int(m.group(2)) == f["row"] and inv.get(m.group(1)) and inv[m.group(1)] != f["column_key"]:
            out.append(inv[m.group(1)])
    return out


def _decorate(conn, document, findings, meta, version_id, letters=None):
    s = settings_service.get_all(conn)
    rctx = safety.ruleset_context(conn, version_id, meta)
    rmeta = engine.rules_meta(conn)
    titles = {k: {ck: t for ck, t in spec["columns"].items()} for k, spec in tpl()["sheets"].items()}
    skipped = {r["finding_key"] for r in rows(conn, "SELECT finding_key FROM work_skips WHERE document_id=?", (document["id"],))}
    req_rules = set(stages_cfg()["request_rules"])
    out = []
    for f in findings:
        reasons = safety.exclusion_reasons(f, s, rctx)
        key = finding_key(f)
        has_sugg = f["suggested"] is not None
        col_title = titles.get(f["sheet_key"], {}).get(f["column_key"], f["column_key"] or "")
        desc = privacy.mask_text(f["description"])
        item = {
            "key": key, "rule_id": f["rule_id"], "rule_version": f["rule_version"],
            "title": rmeta[f["rule_id"]]["name"] if f["rule_id"] in rmeta else f["rule_id"],
            "stage": _stage(f), "sheet_key": f["sheet_key"], "sheet": f["sheet"], "row": f["row"], "cell": f["cell"],
            "column_key": f["column_key"], "column_title": col_title,
            "location": f"{f['sheet']} · {f['row']}행 · {col_title or f['cell']}({f['cell']})",
            "description": desc, "reason": f.get("reason"),
            "current": f["current"], "current_text": explainer.fmt_value(f["current"], f["column_key"]),
            "suggested": f["suggested"],
            "suggested_text": explainer.fmt_value(f["suggested"], f["column_key"]) if has_sugg else None,
            "impact": f["impact"], "score": f["score"], "grade": f["grade"],
            "reference_only": bool(f["is_sample"]), "eligibility": bool(f["is_eligibility"]),
            "severity": "error" if has_sugg and not f["is_sample"] else "check",
            "source_ref": f["source_ref"], "source_url": f["source_url"],
            "auto_ok": not reasons and has_sugg, "auto_reasons": safety.labels(reasons),
            "can_request": f["rule_id"] in req_rules, "skipped": key in skipped,
            "emp_masked": f["row_key_masked"], "related_cols": _related_cols(f, letters),
        }
        if item["can_request"]:
            item["request_draft"] = request_draft(document, f, desc, col_title)
        out.append(item)
    return out


def request_draft(document, f, desc, col_title):
    emp = f["row_key_masked"] or "-"   # 사번도 일부 가림(고객사는 시트·행 번호로 찾는다)
    return (f"[연말정산 확인 요청] {document['tax_year']} 귀속 · ESRM {document['esrm_request_no']}\n\n"
            f"안녕하세요. 연말정산 검토 중 아래 항목의 확인이 필요합니다.\n"
            f"- 대상: 사번 {emp} ({f['sheet']} 시트 {f['row']}행, {col_title})\n"
            f"- 내용: {desc}\n\n"
            f"해당 직원에게 증빙(가족관계·소득·지출 내역 등)을 확인하시어 공제 여부를 회신 부탁드립니다.\n"
            f"회신 전까지 이 항목은 수정하지 않고 보류합니다.")


def _import_old_skips(conn, document, run, findings):
    """v2.0 리포트에서 '건너뜀'으로 처리한 오류를 처음 열 때 작업 화면의 건너뛰기로 옮긴다(기존 결정 유지)."""
    old = {(r["rule_id"], r["sheet"], r["cell"]) for r in rows(
        conn, "SELECT rule_id, sheet, cell FROM findings WHERE run_id=? AND status='skipped'", (run["id"],))}
    for f in findings:
        if (f["rule_id"], f["sheet"], f["cell"]) in old:
            conn.execute("INSERT OR IGNORE INTO work_skips(document_id, finding_key, actor, created_at) VALUES (?,?,?,?)",
                         (document["id"], finding_key(f), "v2.0 리포트에서 이관", now_str()))


def rule_change(conn, document, items):
    """이 문서가 기준이 바뀐 뒤 다시 검사됐으면, 새 기준 때문에 새로 생기거나 제안 값이 바뀐 지적에 표시를 붙인다.
    직전 기준으로 한 마지막 검사(P)와 새 기준으로 한 첫 검사(L)를 룰·칸 단위로 비교한다. → 요약 dict 또는 None"""
    runs = rows(conn, "SELECT * FROM inspection_runs WHERE document_id=? AND status='done' ORDER BY id DESC", (document["id"],))
    if len(runs) < 2:
        return None
    cur_v = runs[0]["rule_set_version_id"]
    first_new = None
    prev = None
    for r in runs:
        if r["rule_set_version_id"] == cur_v:
            first_new = r
        else:
            prev = r
            break
    if prev is None or first_new is None:
        return None
    from app.services import reinspect
    before = {(f["rule_id"], f["cell"]): f for f in engine.run_findings(conn, prev["id"])}
    diff = reinspect.compare(engine.run_findings(conn, prev["id"]), engine.run_findings(conn, first_new["id"]))
    kinds = {(d["rule_id"], d["cell"]): "added" for d in diff["added"]}
    kinds.update({(d["rule_id"], d["cell"]): "changed" for d in diff["changed"]})
    if not kinds:
        return None
    v = versions.get_version(conn, cur_v)
    title = versions.change_title(conn, v)
    roots = set(versions.changed_rules_between(conn, prev["rule_set_version_id"], cur_v))
    marked = []
    for i in items:
        k = kinds.get((i["rule_id"], i["cell"]))
        if not k:
            continue
        b = before.get((i["rule_id"], i["cell"]))
        i["rule_change"] = {"kind": k, "title": title, "root": i["rule_id"] in roots,
                            "before": explainer.fmt_value(loads(b["suggested_value"], b["suggested_value"]), i["column_key"])
                            if k == "changed" and b and b["suggested_value"] is not None else None}
        marked.append(i)
    open_marked = [i for i in marked if not i["skipped"] and not i["accepted"] and i["issue"]["status"] not in ("resolved",)]
    if not marked:
        return None
    return {"title": title, "version": v["label"], "count": len(open_marked), "total": len(marked),
            "employees": len({(i["sheet_key"], i["row"]) for i in open_marked}),
            "impact_delta": impact._impact_sum(conn, first_new["id"]) - impact._impact_sum(conn, prev["id"]),
            "at": (first_new["finished_at"] or first_new["started_at"] or "")[:16]}


def correction_preview(conn, document, doc):
    """마감 문서에 열린 '정정 검토 대상'이 있으면: 저장 결과는 그대로 두고, 새 기준으로 바뀌는 칸만 메모리에서 계산해
    읽기 전용 카드로 돌려준다(문서를 열면 이것부터 보인다). → {title, version, count, employees, items} 또는 None"""
    if not document.get("closed_at"):
        return None
    impact.collapse_corrections(conn, document["id"])
    corr = impact.latest_correction(conn, document["id"])
    if not corr or not corr["last_version_id"]:
        return None
    rr = one(conn, "SELECT r.prev_run_id, p.rule_set_version_id AS prev_version FROM reinspect_results r "
                   "JOIN inspection_runs p ON p.id=r.prev_run_id WHERE r.document_id=? AND r.rule_set_version_id=? "
                   "ORDER BY r.id DESC LIMIT 1", (document["id"], corr["last_version_id"]))
    if not rr:
        return None
    from app.services import reinspect
    v = versions.get_version(conn, corr["last_version_id"])
    before, _m = evaluate_doc(conn, document, doc, rr["prev_version"])
    after, meta = evaluate_doc(conn, document, doc, v["id"])
    b = {(f["rule_id"], f["cell"]): f for f in before}
    as_rows = lambda fs: [{"rule_id": f["rule_id"], "cell": f["cell"], "suggested_value": dumps(f["suggested"])} for f in fs]
    diff = reinspect.compare(as_rows(before), as_rows(after))
    kinds = {(d["rule_id"], d["cell"]): "added" for d in diff["added"]}
    kinds.update({(d["rule_id"], d["cell"]): "changed" for d in diff["changed"]})
    gone = {(d["rule_id"], d["cell"]) for d in diff["removed"]}
    picked = [f for f in after if (f["rule_id"], f["cell"]) in kinds]
    removed = [f for f in before if (f["rule_id"], f["cell"]) in gone]
    if not picked and not removed:
        return None
    cause = rule_causes(conn, rr["prev_version"], v["id"])          # 룰 → 그 룰 값을 마지막으로 바꾼 개정 제목
    roots = set(cause)
    items = _decorate(conn, document, picked, meta, v["id"], doc.letters) + \
        _decorate(conn, document, removed, meta, rr["prev_version"], doc.letters)
    for i, f in zip(items, picked + removed):
        key = (f["rule_id"], f["cell"])
        k = kinds.get(key, "removed")
        old = b.get(key)
        i["key"] = "rc:" + i["key"]
        i["preview"], i["skipped"], i["accepted"] = True, False, False
        i["issue"] = {"id": None, "status": "preview", "owner": "operator"}
        i["rule_change"] = {"kind": k, "root": f["rule_id"] in roots, "title": cause.get(f["rule_id"]),
                            "before": explainer.fmt_value(old["suggested"], i["column_key"])
                            if k == "changed" and old and old["suggested"] is not None else None}
    # 따라 바뀐 칸(합계·산식)은 같은 행의 원인 칸 개정 제목을 쓴다
    by_row = {(i["sheet_key"], i["row"]): i["rule_change"]["title"] for i in items if i["rule_change"]["title"]}
    any_title = next(iter(dict.fromkeys(t for t in cause.values() if t)), versions.change_title(conn, v))
    for i in items:
        if not i["rule_change"]["title"]:
            i["rule_change"]["title"] = by_row.get((i["sheet_key"], i["row"])) or any_title
    titles = list(dict.fromkeys(i["rule_change"]["title"] for i in items if i["rule_change"]["root"])) or [any_title]
    return {"title": " · ".join(titles), "version": v["label"], "count": len(items),
            "employees": len({(i["sheet_key"], i["row"]) for i in items}), "items": items}


def rule_causes(conn, from_version_id, to_version_id):
    """두 기준 버전 사이에 값이 달라진 룰 → 그 룰을 마지막으로 바꾼 버전의 개정 제목."""
    net = set(versions.changed_rules_between(conn, from_version_id, to_version_id))
    if not net:
        return {}
    a, b = versions.get_version(conn, from_version_id), versions.get_version(conn, to_version_id)
    chain = rows(conn, "SELECT * FROM rule_set_versions WHERE tax_year=? AND activated_at IS NOT NULL "
                       "AND (activated_at>? OR (activated_at=? AND id>?)) AND (activated_at<? OR (activated_at=? AND id<=?)) "
                       "ORDER BY activated_at, id",
                 (b["tax_year"], a["activated_at"] or "", a["activated_at"] or "", a["id"],
                  b["activated_at"] or "", b["activated_at"] or "", b["id"]))
    out, prev = {}, a["id"]
    for v in chain:
        for r in versions.changed_rules_between(conn, prev, v["id"]):
            if r in net:
                out[r] = versions.change_title(conn, v)
        prev = v["id"]
    return out


def state(conn, document, actor=None):
    """작업 화면 전체 상태(JSON 직렬화 가능). 이슈(오류 추적)도 여기서 검사 결과와 맞춘다."""
    from app.services import resume
    doc, path, ver = load_current(conn, document)
    version, run = pinned_version(conn, document)
    findings, meta = evaluate_doc(conn, document, doc, version["id"])
    if run and not one(conn, "SELECT 1 FROM work_summary WHERE document_id=?", (document["id"],)):
        _import_old_skips(conn, document, run, findings)
    items = _decorate(conn, document, findings, meta, version["id"], doc.letters)
    issues.sync(conn, document, items, findings, version["id"], actor)
    followup.close_finished(conn, document["id"], actor)
    reqs = followup.open_map(conn, document["id"])
    for i in items:
        i["request"] = reqs.get(i["issue"]["id"])
        i["evidence"] = followup.evidence_for(i["rule_id"]) if i["issue"]["owner"] == "employee" else []
        i["accepted"] = i["issue"]["status"] == "accepted"
    change = rule_change(conn, document, items)
    open_items = [i for i in items if not i["skipped"] and not i["accepted"]]
    s1 = sum(1 for i in open_items if i["stage"] == 1)
    s2 = sum(1 for i in open_items if i["stage"] == 2)
    conn.execute("INSERT INTO work_summary(document_id, open_count, stage1, stage2, revision_no, updated_at) VALUES (?,?,?,?,?,?) "
                 "ON CONFLICT(document_id) DO UPDATE SET open_count=excluded.open_count, stage1=excluded.stage1, "
                 "stage2=excluded.stage2, revision_no=excluded.revision_no, updated_at=excluded.updated_at",
                 (document["id"], len(open_items), s1, s2, ver, now_str()))
    return {
        "document": {"id": document["id"], "name": document["original_name"], "request_no": document["esrm_request_no"],
                     "client_code": document["client_code"], "tax_year": document["tax_year"], "revision": ver,
                     "closed_at": document.get("closed_at"), "closed_by": document.get("closed_by"),
                     "unlock_requested_at": document.get("unlock_requested_at"),
                     "unlock_requested_by": document.get("unlock_requested_by"), "unlock_reason": document.get("unlock_reason")},
        "corrections": impact.corrections(conn, document["id"]),
        "version": {"id": version["id"], "label": version["label"], "is_latest": not newer_versions(conn, document, version)},
        "notice": len(newer_versions(conn, document, version)),
        "rule_change": change,
        "correction_preview": correction_preview(conn, document, doc),
        "fix_mode": settings_service.get(conn, "fix_mode"),
        "sheets": sheet_payload(doc),
        "findings": items,
        "counts": {"1": s1, "2": s2, "skipped": sum(1 for i in items if i["skipped"])},
        "requests": followup.list_for(conn, document["id"]),
        "auto_fixed": auto_fixed_list(conn, document["id"]),
        "issues": issues.summary(conn, document["id"]),
        "progress": issues.progress(conn, document["id"],
                                    {issues.emp_key(r.text("emp_no")) for k in ("employees", "results") for r in doc.rows(k)},
                                    settings_service.today(conn).isoformat()),
        "review_ids": resume.review_issue_ids(conn, document["id"]),
        "today": settings_service.today(conn).isoformat(),
        "owners": issues.owner_labels(),
    }


def newer_versions(conn, document, version):
    """고정 버전 이후 활성화된 같은 귀속연도 기준 버전들(= 이 문서에 영향 주는 기준 변경)."""
    return rows(conn, "SELECT id, label, activated_at FROM rule_set_versions WHERE tax_year=? AND activated_at IS NOT NULL "
                      "AND status IN ('active','superseded') AND id<>? AND (activated_at>? OR (activated_at=? AND id>?)) "
                      "ORDER BY activated_at, id",
                (document["tax_year"], version["id"], version["activated_at"] or "", version["activated_at"] or "", version["id"]))


def validate_row(conn, tax_year, sheet_key, values, row_no=None, document=None):
    """한 행 검사: (문서가 있으면 그 작업 사본에 행을 끼워) 해당 행의 오류만 돌려준다."""
    if sheet_key not in tpl()["sheets"]:
        raise WorkError("알 수 없는 시트입니다")
    spec = tpl()["sheets"][sheet_key]
    if document is not None:
        base, _p, _v = load_current(conn, document)
        version, _run = pinned_version(conn, document)
        doc = Document(tax_year=base.tax_year, sheets={k: list(v) for k, v in base.sheets.items()},
                       letters=copy.deepcopy(base.letters))
    else:
        version = versions.active_version(conn, int(tax_year))
        doc = Document(tax_year=int(tax_year), sheets={k: [] for k in tpl()["sheets"]},
                       letters={k: {ck: get_column_letter(i) for i, ck in enumerate(s["columns"], 1)} for k, s in tpl()["sheets"].items()})
    letters = doc.letters.get(sheet_key) or {ck: get_column_letter(i) for i, ck in enumerate(spec["columns"], 1)}
    for ck in spec["columns"]:
        letters.setdefault(ck, get_column_letter(len(letters) + 1))
    doc.letters[sheet_key] = letters
    vals = {ck: coerce(sheet_key, ck, values.get(ck)) for ck in spec["columns"]}
    sheet_rows = doc.sheets.setdefault(sheet_key, [])
    row_no = int(row_no) if row_no else (max([r.row for r in sheet_rows], default=1) + 1)
    new_row = Row(sheet_key, spec["name"], row_no, vals, letters)
    doc.sheets[sheet_key] = [r for r in sheet_rows if r.row != row_no] + [new_row]
    doc.sheets[sheet_key].sort(key=lambda r: r.row)
    if document is None:
        document = {"id": 0, "client_code": "", "tax_year": int(tax_year), "esrm_request_no": ""}
    findings, meta = evaluate_doc(conn, document, doc, version["id"])
    mine = [f for f in findings if f["sheet_key"] == sheet_key and f["row"] == row_no]
    return _decorate(conn, document, mine, meta, version["id"], doc.letters) if document.get("id") else [
        {"rule_id": f["rule_id"], "cell": f["cell"], "column_key": f["column_key"], "row": f["row"],
         "description": privacy.mask_text(f["description"]), "suggested": f["suggested"]} for f in mine]


# ── 쓰기(새 수정본) ───────────────────────────────────────
def _header_letter(ws, title):
    last = 0
    for c in ws[1]:
        if c.value is not None and str(c.value).strip() != "":
            last = c.column
            if str(c.value).strip() == title:
                return c.column_letter
    ws.cell(row=1, column=last + 1, value=title)
    return get_column_letter(last + 1)


def apply_edits(conn, document, edits, method, actor):
    """edits: [{sheet_key, row, col_key, value, rule_id?, rule_version?, suggestion?}] → 적용된 change_log id 목록."""
    if method not in ("confirm", "auto", "bulk", "manual_edited"):
        raise WorkError("알 수 없는 수정 방식")
    sheets = tpl()["sheets"]
    src, cur_ver = fixer.current_file(conn, document)
    version, run = pinned_version(conn, document)
    wb = load_workbook(src)
    pending = []
    for e in edits:
        sk, ck = e.get("sheet_key"), e.get("col_key")
        if sk not in sheets or ck not in sheets[sk]["columns"]:
            raise WorkError(f"알 수 없는 칸입니다: {sk}.{ck}")
        row = int(e.get("row") or 0)
        if row < 2 or row > 5000:
            raise WorkError("행 번호가 올바르지 않습니다")
        ws = wb[sheets[sk]["name"]]
        letter = _header_letter(ws, sheets[sk]["columns"][ck])
        cell = ws[f"{letter}{row}"]
        if cell.data_type == "f" or (isinstance(cell.value, str) and cell.value.startswith("=")):
            raise WorkError("수식 칸은 바꿀 수 없습니다(엑셀에서 직접 확인하세요)")
        new = coerce(sk, ck, e.get("value"))
        old = _plain(cell.value)
        if (old if old != "" else None) == new:
            continue
        cell.value = new
        pending.append((sheets[sk]["name"], f"{letter}{row}", old, new, e))
    if not pending:
        wb.close()
        return []
    rev_id, path = fixer._new_revision(conn, document, cur_ver + 1, actor)
    ts, ids = now_str(), []
    for sheet_name, cell_ref, old, new, e in pending:
        cur = conn.execute(
            "INSERT INTO change_log(document_id, finding_id, revision_id, sheet, cell, old_value, new_value, original_suggestion, "
            "rule_id, rule_version, rule_set_label, method, actor, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (document["id"], None, rev_id, sheet_name, cell_ref, dumps(old), dumps(new),
             dumps(e["suggestion"]) if e.get("suggestion") is not None else None,
             e.get("rule_id"), e.get("rule_version"), version["label"] if version else None, method, actor, ts))
        ids.append(cur.lastrowid)
    fixer._write_changelog_sheet(conn, wb, document["id"])
    wb.save(path)
    wb.close()
    rule_ids = [e.get("rule_id") for *_x, e in pending]
    action = {"confirm": "FIX_APPROVE", "auto": "FIX_AUTO", "bulk": "FIX_BULK", "manual_edited": "CELL_EDIT"}[method]
    audit.log(conn, actor, action, "document", document["id"],
              {"cells": [f"{s}!{c}" for s, c, *_ in pending], "rules": [r for r in rule_ids if r], "revision": cur_ver + 1})
    if method in ("confirm", "auto", "bulk"):
        esrm_service.record(conn, document["esrm_request_no"], "AUTO_FIXED" if method == "auto" else "FIX_APPROVED",
                            esrm_service.edit_payload(run, document["id"], rule_ids, method, actor),
                            client_code=document["client_code"])
    return ids


def preview_fix(conn, document, key, value=None):
    """[수정하면?] 미리보기: 작업 사본을 복사해 값을 바꿔 다시 검사한다(저장하지 않음, 룰 코드만).
    → 이 수정으로 사라지는 오류, 새로 생기는 오류(예: 정산결과 기대값 변화), 영향 금액."""
    item, f = _find(conn, document, key)
    new = f["suggested"] if value is None else value
    if new is None:
        raise WorkError("제안 값이 없는 오류입니다")
    base, _p, _v = load_current(conn, document)
    version, _run = pinned_version(conn, document)
    sheets = {k: list(v) for k, v in base.sheets.items()}
    rows_ = sheets.get(f["sheet_key"], [])
    for n, r in enumerate(rows_):
        if r.row == f["row"]:
            vals = dict(r.values)
            vals[f["column_key"]] = coerce(f["sheet_key"], f["column_key"], new)
            rows_[n] = Row(r.sheet_key, r.sheet_name, r.row, vals, r.letters)
            break
    doc2 = Document(tax_year=base.tax_year, sheets=sheets, letters=copy.deepcopy(base.letters))
    before, meta = evaluate_doc(conn, document, base, version["id"])
    after, meta2 = evaluate_doc(conn, document, doc2, version["id"])
    bk = {issues.issue_key(x): x for x in before}
    ak = {issues.issue_key(x): x for x in after}
    gone_f = [x for k, x in bk.items() if k not in ak]
    new_f = [x for k, x in ak.items() if k not in bk]
    gone = _decorate(conn, document, gone_f, meta, version["id"], base.letters)
    added = _decorate(conn, document, new_f, meta2, version["id"], doc2.letters)
    short = lambda i: {"title": i["title"], "location": i["location"], "current_text": i["current_text"],
                       "suggested_text": i["suggested_text"], "impact": i["impact"]}
    return {"preview": {"cell": item["location"], "from": item["current_text"],
                        "to": explainer.fmt_value(new, f["column_key"]), "impact": f["impact"],
                        "resolves": [short(i) for i in gone], "creates": [short(i) for i in added]}}


def _find(conn, document, key):
    doc, _p, _v = load_current(conn, document)
    version, _run = pinned_version(conn, document)
    findings, meta = evaluate_doc(conn, document, doc, version["id"])
    for item, f in zip(_decorate(conn, document, findings, meta, version["id"]), findings):
        if item["key"] == key:
            return item, f
    raise WorkError("이미 처리됐거나 사라진 오류입니다. 화면을 새로 고칩니다.")


def fix(conn, document, key, actor, value=None):
    """카드의 [수정할까요?]: 서버에서 다시 계산한 제안 값(또는 직접 입력 값)으로 수정."""
    item, f = _find(conn, document, key)
    if value is None and f["suggested"] is None:
        raise WorkError("제안 값이 없는 오류입니다. 값을 직접 입력하세요.")
    new = f["suggested"] if value is None else value
    return apply_edits(conn, document, [{"sheet_key": f["sheet_key"], "row": f["row"], "col_key": f["column_key"], "value": new,
                                         "rule_id": f["rule_id"], "rule_version": f["rule_version"],
                                         "suggestion": f["suggested"]}],
                       "confirm" if value is None else "manual_edited", actor)


def skip(conn, document, key, actor, undo=False):
    if undo:
        conn.execute("DELETE FROM work_skips WHERE document_id=? AND finding_key=?", (document["id"], key))
        audit.log(conn, actor, "FIX_SKIP_UNDO", "document", document["id"], {"key": key.split("|")[0]})
        return
    _find(conn, document, key)
    conn.execute("INSERT OR IGNORE INTO work_skips(document_id, finding_key, actor, created_at) VALUES (?,?,?,?)",
                 (document["id"], key, actor, now_str()))
    audit.log(conn, actor, "FIX_SKIP", "document", document["id"], {"key": key.split("|")[0] + "|" + key.split("|")[2]})


def auto_fix(conn, document, actor="system(자동 수정)"):
    """안전 조건(공제 요건 판단 제외, 고액·저신뢰도·샘플값·인적사항·최근 변경 룰 제외)을 모두 만족하는 오류만 수정."""
    doc, _p, _v = load_current(conn, document)
    version, _run = pinned_version(conn, document)
    findings, meta = evaluate_doc(conn, document, doc, version["id"])
    items = _decorate(conn, document, findings, meta, version["id"])
    reverted_cells = {(r["sheet"], r["cell"]) for r in rows(
        conn, "SELECT c.sheet, c.cell FROM change_log c WHERE c.document_id=? AND c.method='auto' AND c.id IN "
              "(SELECT reverts_change_id FROM change_log WHERE document_id=? AND reverts_change_id IS NOT NULL)",
        (document["id"], document["id"]))}
    edits, seen = [], set()
    for item, f in zip(items, findings):
        if not item["auto_ok"] or item["skipped"] or f["is_eligibility"]:
            continue
        cell = (f["sheet"], f["cell"])
        if cell in seen or cell in reverted_cells:   # 사람이 되돌린 자동 수정은 다시 하지 않음
            continue
        seen.add(cell)
        edits.append({"sheet_key": f["sheet_key"], "row": f["row"], "col_key": f["column_key"], "value": f["suggested"],
                      "rule_id": f["rule_id"], "rule_version": f["rule_version"], "suggestion": f["suggested"]})
    return apply_edits(conn, document, edits, "auto", actor) if edits else []


def bulk_fix(conn, document, rule_id, actor):
    """[같은 오류 모두 수정]: 한 룰의 오류 중 자동 수정 안전 조건을 모두 만족하고, 아직 담당자 처리 단계(미처리·수정 검토 중)인
    것만 제안 값으로 고친다. 공제 요건 판단·요청 중·관리자 검토 중인 오류는 건드리지 않는다."""
    doc, _p, _v = load_current(conn, document)
    version, _run = pinned_version(conn, document)
    findings, meta = evaluate_doc(conn, document, doc, version["id"])
    items = _decorate(conn, document, findings, meta, version["id"])
    state_by_key = {r["issue_key"]: r["status"] for r in rows(conn, "SELECT issue_key, status FROM issues WHERE document_id=?",
                                                               (document["id"],))}
    edits, seen = [], set()
    for item, f in zip(items, findings):
        if f["rule_id"] != rule_id or not item["auto_ok"] or item["skipped"] or f["is_eligibility"]:
            continue
        if state_by_key.get(issues.issue_key(f), "open") not in ("open", "in_review"):
            continue
        cell = (f["sheet"], f["cell"])
        if cell in seen:
            continue
        seen.add(cell)
        edits.append({"sheet_key": f["sheet_key"], "row": f["row"], "col_key": f["column_key"], "value": f["suggested"],
                      "rule_id": f["rule_id"], "rule_version": f["rule_version"], "suggestion": f["suggested"]})
    if not edits:
        raise WorkError("안전 조건을 만족하는 같은 오류가 없습니다")
    return apply_edits(conn, document, edits, "bulk", actor)


def auto_fixed_list(conn, document_id):
    rev = fixer.reverted_ids(conn, document_id)
    out = []
    for c in rows(conn, "SELECT * FROM change_log WHERE document_id=? AND method='auto' ORDER BY id DESC", (document_id,)):
        if c["id"] in rev:
            continue
        out.append({"id": c["id"], "sheet": c["sheet"], "cell": c["cell"], "rule_id": c["rule_id"],
                    "old": explainer.fmt_value(loads(c["old_value"])), "new": explainer.fmt_value(loads(c["new_value"])),
                    "at": c["created_at"]})
    return out


def revert(conn, document, change_id, actor):
    ch = one(conn, "SELECT * FROM change_log WHERE id=? AND document_id=?", (change_id, document["id"]))
    if ch is None:
        raise WorkError("수정 이력을 찾을 수 없습니다")
    try:
        fixer.revert_change(conn, change_id, actor)
    except fixer.FixError as e:
        raise WorkError(str(e)) from None
    _version, run = pinned_version(conn, document)
    esrm_service.record(conn, document["esrm_request_no"], "FIX_APPROVED",
                        esrm_service.edit_payload(run, document["id"], [ch["rule_id"]], "revert", actor),
                        client_code=document["client_code"])


def recheck(conn, document, actor):
    """최신 기준으로 다시 검사: 작업 사본으로 새 검수 실행(고정 버전이 최신으로 이동)."""
    path, _ver = fixer.current_file(conn, document)
    prev = engine.latest_run(conn, document["id"])
    run = engine.run_inspection(conn, document["id"], actor, trigger="manual", parent_run_id=prev["id"] if prev else None,
                                source_path=path)
    if settings_service.get(conn, "fix_mode") == "auto":
        auto_fix(conn, document)
    return run


def download_bytes(conn, document):
    """작업 사본 + 변경 이력 시트."""
    src, _ver = fixer.current_file(conn, document)
    wb = load_workbook(src)
    fixer._write_changelog_sheet(conn, wb, document["id"])
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


# ── 새 문서 ───────────────────────────────────────────────
def blank_workbook_bytes():
    wb = Workbook()
    wb.remove(wb.active)
    for key, spec in tpl()["sheets"].items():
        ws = wb.create_sheet(spec["name"])
        ws.append(list(spec["columns"].values()))
        for c in ws[1]:
            c.font = Font(bold=True)
            c.fill = PatternFill("solid", fgColor="FFE2D4")
        for i in range(1, len(spec["columns"]) + 1):
            ws.column_dimensions[get_column_letter(i)].width = 16
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def create_blank(conn, request_no, tax_year, actor):
    name = f"직접입력_{request_no}_{tax_year}.xlsx"
    doc = documents.save_upload(conn, name, blank_workbook_bytes(), request_no, tax_year, actor)
    engine.run_inspection(conn, doc["id"], actor)
    return doc


def get_prefs(conn, user_id, key):
    r = one(conn, "SELECT value FROM user_prefs WHERE user_id=? AND key=?", (user_id, key))
    return r["value"] if r else None


def set_pref(conn, user_id, key, value):
    conn.execute("INSERT INTO user_prefs(user_id, key, value) VALUES (?,?,?) ON CONFLICT(user_id, key) DO UPDATE SET value=excluded.value",
                 (user_id, key, value))
