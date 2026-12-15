import os

import pytest

os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("MOCK_STEP_MIN_MS", "0")
os.environ.setdefault("MOCK_STEP_MAX_MS", "0")
os.environ.setdefault("PLAN_SHORT_MS", "0")
os.environ.setdefault("PLAN_LONG_MS", "0")

import fakeredis.aioredis

from app.store import append_event, create_task, get_task, list_events, now_iso
from worker.main import process_task


@pytest.mark.asyncio
async def test_agent_loop_emits_expected_events():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    task_id = "test-task-1"
    await create_task(
        redis,
        {
            "id": task_id,
            "status": "queued",
            "prompt": "do something simple",
            "steps": 3,
            "result": None,
            "error": None,
            "queued_at": now_iso(),
            "started_at": None,
            "finished_at": None,
        },
    )
    await append_event(redis, task_id, {"type": "queued", "task_id": task_id, "ts": now_iso(), "message": "Task queued"})

    await process_task(redis, task_id)

    task = await get_task(redis, task_id)
    assert task["status"] == "done"
    assert task["result"]
    assert task["started_at"] is not None
    assert task["finished_at"] is not None

    events = await list_events(redis, task_id)
    types = [e["type"] for e in events]
    assert types[0] == "queued"
    assert "started" in types
    assert "step" in types
    assert types[-1] == "done"
    # steps include tool events + reasoning events; total >= 1
    step_events = [e for e in events if e["type"] == "step"]
    assert len(step_events) >= 1
    # all events have seq
    assert all("seq" in e for e in events)
