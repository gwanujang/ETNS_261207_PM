"""교체 가능한 수집기.

각 수집기는 fetch(source) -> list[dict] 를 구현한다. 항목 dict 키:
title, url, content, published_at, (선택) promulgation_date, effective_date, tax_year, proposed_changes
사이트 구조가 바뀌면 해당 수집기만 교체하거나 parse_config를 고치면 된다.
"""
import json

from config.settings import SAMPLE_SOURCES_DIR

TIMEOUT = 10
UA = {"User-Agent": "payroll-rule-monitor/0.1 (MVP)"}


class CollectorError(Exception):
    pass


class Collector:
    name = "base"

    def fetch(self, source: dict) -> list:
        raise NotImplementedError


class SampleCollector(Collector):
    """샘플 데이터 모드: data/sample_sources/*.json 에서 출처명이 같은 항목을 돌려준다."""
    name = "sample"

    def __init__(self, sample_dir=SAMPLE_SOURCES_DIR):
        self.sample_dir = sample_dir

    def fetch(self, source):
        out = []
        for p in sorted(self.sample_dir.glob("*.json")):
            data = json.loads(p.read_text(encoding="utf-8"))
            for it in data.get("items", []):
                if it.get("source_name") == source["name"]:
                    d = {k: v for k, v in it.items() if k != "source_name"}
                    d["_sample"] = True
                    out.append(d)
        return out


class ManualCollector(Collector):
    """수동 등록 출처: 자동 수집하지 않는다(화면의 수동 등록으로 입력)."""
    name = "manual"

    def fetch(self, source):
        return []


class RssCollector(Collector):
    name = "rss"

    def fetch(self, source):
        if not source.get("url"):
            raise CollectorError("RSS URL이 비어 있습니다. 출처 관리에서 URL을 입력하세요.")
        import feedparser
        import requests
        resp = requests.get(source["url"], headers=UA, timeout=TIMEOUT)
        resp.raise_for_status()
        feed = feedparser.parse(resp.content)
        if feed.bozo and not feed.entries:
            raise CollectorError(f"RSS 파싱 실패: {feed.bozo_exception}")
        out = []
        for e in feed.entries[:50]:
            out.append({
                "title": e.get("title", "").strip(),
                "url": e.get("link"),
                "content": e.get("summary", "") or e.get("description", ""),
                "published_at": (e.get("published") or e.get("updated") or "")[:25],
            })
        return out


class HtmlCollector(Collector):
    """목록 페이지 HTML을 CSS 선택자로 파싱. parse_config: item_selector, title_selector, link_selector."""
    name = "html"

    def fetch(self, source):
        cfg = source.get("parse_config") or {}
        if not source.get("url") or not cfg.get("item_selector"):
            raise CollectorError("HTML 수집기는 URL과 parse_config.item_selector가 필요합니다(출처 관리에서 설정).")
        import requests
        from bs4 import BeautifulSoup
        from urllib.parse import urljoin
        resp = requests.get(source["url"], headers=UA, timeout=TIMEOUT)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        out = []
        for node in soup.select(cfg["item_selector"])[:50]:
            t = node.select_one(cfg["title_selector"]) if cfg.get("title_selector") else node
            a = node.select_one(cfg["link_selector"]) if cfg.get("link_selector") else node.find("a")
            title = (t.get_text(" ", strip=True) if t else "").strip()
            if not title:
                continue
            href = a.get("href") if a else None
            out.append({"title": title, "url": urljoin(source["url"], href) if href else source["url"],
                        "content": node.get_text(" ", strip=True), "published_at": ""})
        return out


REGISTRY = {c.name: c for c in (SampleCollector, ManualCollector, RssCollector, HtmlCollector)}


def get_collector(source: dict, sample_mode: bool) -> Collector:
    if sample_mode:
        return SampleCollector()
    cls = REGISTRY.get(source.get("collector_type"), ManualCollector)
    return cls()
