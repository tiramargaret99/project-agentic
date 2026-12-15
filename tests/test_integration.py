import os

import pytest

os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("PLAN_SHORT_MS", "0")
os.environ.setdefault("PLAN_LONG_MS", "0")
os.environ.setdefault("PLAN_LONG_RATIO", "0")
os.environ.setdefault("MOCK_STEP_MIN_MS", "0")
os.environ.setdefault("MOCK_STEP_MAX_MS", "0")

import fakeredis.aioredis
from fastapi.testclient import TestClient

from app import main as app_main
from app.store import get_task, list_events
from worker.main import process_task


@pytest.fixture()
def fake_redis():
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


@pytest.fixture()
def client(monkeypatch, fake_redis):
    monkeypatch.setattr(
        app_main,
        "Redis",
        type("R", (), {"from_url": staticmethod(lambda *a, **k: fake_redis)}),
    )
    with TestClient(app_main.app) as c:
        yield c


def test_submit_then_worker_completes_and_events_available(client, fake_redis):
    import asyncio

    # submit
    r = client.post("/api/tasks", json={"prompt": "calculate: 1+2", "steps": 3})
    assert r.status_code == 202
    body = r.json()
    task_id = body["id"]
    assert body["status"] == "queued"

    # run worker processing synchronously in test
    asyncio.run(process_task(fake_redis, task_id))

    # check task
    task = asyncio.run(get_task(fake_redis, task_id))
    assert task is not None
    assert task["status"] == "done"
    assert task["result"] is not None
    assert "1+2" in task["result"] or "3" in task["result"]

    events = asyncio.run(list_events(fake_redis, task_id))
    types = [e["type"] for e in events]
    assert "queued" in types
    assert "started" in types
    assert "done" in types
    # should have step events
    assert types.count("step") >= 1
    # seqs monotonic
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)

    # GET endpoint returns done task
    r2 = client.get(f"/api/tasks/{task_id}")
    assert r2.status_code == 200
    assert r2.json()["status"] == "done"


def test_get_unknown_task_404(client):
    r = client.get("/api/tasks/nonexistent")
    assert r.status_code == 404
