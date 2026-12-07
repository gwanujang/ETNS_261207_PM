import os
import re
import shutil
import sys
import uuid
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """임시 DB + 프로젝트 안 임시 storage 폴더(상대 경로 저장 규칙 때문에 프로젝트 내부여야 함)."""
    import app.adapters.esrm as esrm_adapter
    import app.services.documents as documents
    import app.services.fixing.fixer as fixer
    storage = BASE / "storage" / f"_test_{uuid.uuid4().hex[:8]}"
    for mod in (documents, fixer, esrm_adapter):
        monkeypatch.setattr(mod, "STORAGE_DIR", storage)
    # TEST_DATABASE_URL 이 있으면 Postgres(Supabase)에서 테스트마다 임시 스키마를 만들어 돌린다
    pg = os.environ.get("TEST_DATABASE_URL")
    schema = f"test_{uuid.uuid4().hex[:10]}"
    if pg:
        monkeypatch.setenv("DATABASE_URL", pg)
        monkeypatch.setenv("DB_SCHEMA", schema)
    yield {"db": tmp_path / "test.db", "storage": storage}
    shutil.rmtree(storage, ignore_errors=True)
    if pg:
        import psycopg
        with psycopg.connect(pg, autocommit=True) as c:
            c.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


@pytest.fixture()
def app(env):
    from app import create_app
    return create_app({"TESTING": True, "DB_PATH": env["db"]})


@pytest.fixture()
def conn(app):
    from app.db import connect
    c = connect(app.config["DB_PATH"])
    yield c
    c.close()


def _csrf(client):
    with client.session_transaction() as s:
        s.setdefault("_csrf", "t" * 32)
        return s["_csrf"]


def login(client, username, password, new_password=None):
    tok = _csrf(client)
    r = client.post("/login", data={"username": username, "password": password, "_csrf": tok})
    assert r.status_code == 302, r.data[:300]
    tok = _csrf(client)  # 로그인 시 세션이 새로 만들어지므로 토큰을 다시 읽는다
    if new_password:
        r = client.post("/password", data={"current": password, "new": new_password, "new2": new_password, "_csrf": tok})
        assert r.status_code == 302, r.data.decode()[:500]
    return tok


@pytest.fixture()
def admin(app):
    c = app.test_client()
    c.tok = login(c, "admin", "1234")
    return c


@pytest.fixture()
def operator(app):
    c = app.test_client()
    c.tok = login(c, "operator", "operator1234!", "Oper-pass-9876!")
    return c


@pytest.fixture()
def sample_xlsx():
    d = BASE / "samples"
    files = sorted(d.glob("*.xlsx"))
    if not files:
        from scripts.make_sample_xlsx import build_all
        build_all()
    return {p.name: p for p in d.glob("*.xlsx")}
