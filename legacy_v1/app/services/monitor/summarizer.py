"""요약·영향 룰 추천: 규칙 기반이 기본, LLM은 선택 보조."""
import json
import re

from app.services import llm


def rule_summary(title: str, content: str, limit: int = 180) -> str:
    text = re.sub(r"\s+", " ", content or "").strip()
    sentences = re.split(r"(?<=[.。!?다])\s+", text)
    s = " ".join(sentences[:2]).strip() or (title or "")
    return s if len(s) <= limit else s[:limit].rstrip() + "…"


def rule_impacts(title: str, content: str, rules: list) -> list:
    """룰 keywords가 본문에 등장하면 영향 룰로 추천. [(rule_id, confidence)]"""
    text = f"{title} {content}"
    out = []
    for r in rules:
        kws = r.get("keywords") or []
        hits = [k for k in kws if k and k in text]
        if hits:
            out.append((r["rule_id"], "medium" if len(hits) == 1 else "high"))
    return sorted(set(out))


def summarize(title: str, content: str, rules: list, llm_enabled: bool) -> dict:
    """{'summary', 'summary_by', 'impacts': [(rule_id, confidence, by)]}"""
    summary = rule_summary(title, content)
    by = "rule"
    impacts = [(rid, conf, "rule") for rid, conf in rule_impacts(title, content, rules)]
    if llm.available(llm_enabled):
        catalog = "\n".join(f"{r['rule_id']}: {r['item_name']}" for r in rules)
        prompt = (
            "다음 공문/기사를 2문장으로 요약하고, 영향을 받을 수 있는 룰 ID를 아래 목록에서만 고르세요.\n"
            'JSON으로만 답하세요: {"summary": "...", "rule_ids": ["R-001"]}\n\n'
            f"[룰 목록]\n{catalog}\n\n[제목]\n{title}\n\n[본문]\n{(content or '')[:4000]}"
        )
        text = llm.complete(prompt, llm_enabled, max_tokens=800)
        if text:
            m = re.search(r"\{.*\}", text, re.S)
            try:
                data = json.loads(m.group(0)) if m else {}
            except ValueError:
                data = {}
            if data.get("summary"):
                summary, by = str(data["summary"])[:400], "llm"
            valid = {r["rule_id"] for r in rules}
            have = {i[0] for i in impacts}
            for rid in data.get("rule_ids", []) or []:
                if rid in valid and rid not in have:
                    impacts.append((rid, "low", "llm"))
    return {"summary": summary, "summary_by": by, "impacts": impacts}
