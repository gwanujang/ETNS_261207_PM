"""법령 출처 어댑터. fetch_changes() → [{"source","source_key","observed_on","fields":{...}}]

- SampleLawAdapter: data/sample_law_events/*.json (가상 이벤트, 샘플 시계 이전 것만)
- MolegApiAdapter / AssemblyBillApiAdapter: 공식 API. 엔드포인트·필드명은 config/sources.json, source_field_map.json에서 읽으며
  공식 가이드 기준 확인이 필요하다(실호출 미검증).
"""
import json
import os
import re
from datetime import date

import requests

from config.settings import SAMPLE_LAW_DIR, load_config


class LawSourceError(Exception):
    pass


class LawSourceAdapter:
    code = "base"

    def fetch_changes(self, today: date, laws):
        raise NotImplementedError


class SampleLawAdapter(LawSourceAdapter):
    code = "sample"

    def fetch_changes(self, today, laws):
        out = []
        for p in sorted(SAMPLE_LAW_DIR.glob("*.json")):
            for e in json.loads(p.read_text(encoding="utf-8"))["events"]:
                if e["observed_on"] <= today.isoformat():
                    out.append(e)
        return out


def _norm_date(v):
    if v is None:
        return None
    s = re.sub(r"\D", "", str(v))
    if len(s) == 8:
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return None


def _dig(obj, path):
    for p in path:
        if isinstance(obj, dict):
            obj = obj.get(p)
        elif isinstance(obj, list) and isinstance(p, int) and len(obj) > p:
            obj = obj[p]
        else:
            return None
    return obj


class _ApiAdapter(LawSourceAdapter):
    def _cfg(self):
        return load_config("sources")[self.code], load_config("source_field_map")[self.code]

    def _get(self, url, params, timeout):
        try:
            r = requests.get(url, params=params, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            raise LawSourceError(f"{self.code} 호출 실패: {type(e).__name__}") from None

    def _map(self, row, fmap, today):
        fields = {k: row.get(v) for k, v in fmap["fields"].items() if row.get(v) not in (None, "")}
        for k in list(fields):
            if k.endswith("_date"):
                fields[k] = _norm_date(fields[k])
        key = next((str(row[k]) for k in fmap["source_key"] if row.get(k)), None)
        if not key:
            return None
        return {"source": self.code, "source_key": key, "observed_on": today.isoformat(), "fields": fields}


class MolegApiAdapter(_ApiAdapter):
    code = "moleg"

    def fetch_changes(self, today, laws):
        cfg, fmap = self._cfg()
        oc = os.environ.get(cfg["auth_env"])
        if not oc:
            raise LawSourceError(f"인증값 없음(환경 변수 {cfg['auth_env']})")
        out = []
        for law in laws:
            data = self._get(cfg["list_url"], {**cfg["params"], cfg["auth_param"]: oc, cfg["query_param"]: law}, cfg["timeout"])
            items = _dig(data, fmap["list_path"]) or []
            if isinstance(items, dict):
                items = [items]
            for row in items:
                e = self._map(row, fmap, today)
                if e:
                    e["fields"].setdefault("law_name", law)
                    out.append(e)
        return out


class AssemblyBillApiAdapter(_ApiAdapter):
    code = "assembly"

    def fetch_changes(self, today, laws):
        cfg, fmap = self._cfg()
        key = os.environ.get(cfg["auth_env"])
        service = os.environ.get(cfg["service_id_env"])
        if not key or not service:
            raise LawSourceError(f"인증값 없음(환경 변수 {cfg['auth_env']}, {cfg['service_id_env']})")
        url = cfg["list_url"].format(service_id=service)
        path = [service if p == "{service_id}" else p for p in fmap["list_path"]]
        out = []
        for law in laws:
            data = self._get(url, {**cfg["params"], cfg["auth_param"]: key, cfg["query_param"]: law}, cfg["timeout"])
            for row in _dig(data, path) or []:
                e = self._map(row, fmap, today)
                if e:
                    e["fields"].setdefault("law_name", law)
                    out.append(e)
        return out


ADAPTERS = {"sample": SampleLawAdapter, "moleg": MolegApiAdapter, "assembly": AssemblyBillApiAdapter}
