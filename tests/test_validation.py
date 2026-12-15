import os

import pytest
from fastapi.testclient import TestClient

# Use fakeredis for tests (no real Redis needed).
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("PLAN_SHORT_MS", "0")
os.environ.setdefault("PLAN_LONG_MS", "0")
os.environ.setdefault("PLAN_LONG_RATIO", "0")

import fakeredis.aioredis

from app import main as app_main


@pytest.fixture()
def client(monkeypatch):
    fake = fakeredis.aioredis.FakeRedis(decode_responses=True)

    async def _fake_redis_from_url(*args, **kwargs):
        return fake

    # Patch Redis.from_url used in lifespan
    monkeypatch.setattr(app_main, "Redis", type("R", (), {"from_url": staticmethod(lambda *a, **k: fake)}))

    # Also need the lifespan to not close our shared fake redis unexpectedly on shutdown?
    # our lifespan calls aclose(); fakeredis supports it.
    with TestClient(app_main.app) as c:
        yield c


def test_create_task_rejects_empty_prompt(client):
    r = client.post("/api/tasks", json={"prompt": "", "steps": 2})
    assert r.status_code == 422


def test_create_task_rejects_too_long_prompt(client):
    r = client.post("/api/tasks", json={"prompt": "x" * 2001, "steps": 2})
    assert r.status_code == 422


def test_create_task_rejects_bad_steps(client):
    r = client.post("/api/tasks", json={"prompt": "ok", "steps": 0})
    assert r.status_code == 422
    r = client.post("/api/tasks", json={"prompt": "ok", "steps": 9})
    assert r.status_code == 422


def test_healthz_has_replica_header(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert "replica" in body
    assert "X-Served-By" in r.headers
