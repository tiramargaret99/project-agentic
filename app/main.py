import json
import socket
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from redis.asyncio import Redis

from app.config import settings
from app.models import TaskCreate, TaskDetail, TaskResponse
from app.planner import plan_cost_ms, simulate_planning
from app.store import (
    TASK_CHANNEL_KEY,
    append_event,
    create_task,
    enqueue_task,
    get_task,
    list_events,
    now_iso,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.redis = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        await app.state.redis.ping()
        yield
    finally:
        await app.state.redis.aclose()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.middleware("http")
async def add_served_by_header(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Served-By"] = socket.gethostname()
    return response


@app.get("/healthz")
async def healthz():
    try:
        await app.state.redis.ping()
        redis_ok = True
    except Exception:  # noqa: BLE001
        redis_ok = False
    status = "ok" if redis_ok else "degraded"
    code = 200 if redis_ok else 503
    return JSONResponse(
        status_code=code,
        content={"status": status, "replica": socket.gethostname(), "redis": redis_ok},
    )


@app.post("/api/tasks", status_code=202, response_model=TaskResponse)
async def submit_task(payload: TaskCreate, request: Request):
    # Deterministic CPU-bound planning simulation BEFORE enqueue.
    # This simulates "agent planning" cost on the serving replica.
    cost_ms = plan_cost_ms(payload.prompt, payload.steps, settings)
    # Run in a thread to avoid blocking the event loop's heartbeats in a way that
    # breaks everything? No - we intentionally block this worker process to create
    # real CPU contention per replica (single uvicorn process). But we still want
    # to keep it simple; run inline to model blocking work honestly.
    simulate_planning(payload.prompt, payload.steps, settings)

    task_id = str(uuid.uuid4())
    task = {
        "id": task_id,
        "status": "queued",
        "prompt": payload.prompt,
        "steps": payload.steps,
        "result": None,
        "error": None,
        "queued_at": now_iso(),
        "started_at": None,
        "finished_at": None,
        "planning_ms": cost_ms,
    }
    redis: Redis = request.app.state.redis
    await create_task(redis, task)
    await enqueue_task(redis, task_id)
    await append_event(
        redis,
        task_id,
        {"type": "queued", "task_id": task_id, "ts": now_iso(), "message": "Task queued"},
    )
    return TaskResponse(id=task_id, status="queued")


@app.get("/api/tasks/{task_id}", response_model=TaskDetail)
async def get_task_detail(task_id: str, request: Request):
    redis: Redis = request.app.state.redis
    task = await get_task(redis, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")
    # ensure required fields exist
    for key in ["result", "error", "queued_at", "started_at", "finished_at"]:
        task.setdefault(key, None)
    return TaskDetail(**task)


@app.get("/api/tasks/{task_id}/events")
async def task_events(task_id: str, request: Request):
    redis: Redis = request.app.state.redis
    task = await get_task(redis, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="task not found")

    async def event_stream():
        # Replay past events from Redis list so a different replica can serve this.
        last_seq = 0
        history = await list_events(redis, task_id)
        for event in history:
            last_seq = max(last_seq, int(event.get("seq", 0)))
            yield _sse_format(event)

        # If already terminal, no need to subscribe.
        if history and history[-1].get("type") in {"done", "error"}:
            return

        pubsub = redis.pubsub()
        channel = TASK_CHANNEL_KEY.format(task_id=task_id)
        await pubsub.subscribe(channel)
        try:
            # Re-check history after subscribe to close race window.
            history2 = await list_events(redis, task_id)
            for event in history2:
                seq = int(event.get("seq", 0))
                if seq > last_seq:
                    last_seq = seq
                    yield _sse_format(event)
                    if event.get("type") in {"done", "error"}:
                        return

            while True:
                if await request.is_disconnected():
                    break
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=1.0
                )
                if message is None:
                    # Keepalive comment to prevent idle timeouts through proxies.
                    yield ": keepalive\n\n"
                    # Also check terminal status in case we missed a publish.
                    current = await get_task(redis, task_id)
                    if current and current.get("status") in {"done", "failed"}:
                        # drain any remaining history
                        tail = await list_events(redis, task_id)
                        for event in tail:
                            seq = int(event.get("seq", 0))
                            if seq > last_seq:
                                last_seq = seq
                                yield _sse_format(event)
                        return
                    continue
                data = message.get("data")
                if isinstance(data, bytes):
                    data = data.decode("utf-8")
                event = json.loads(data)
                seq = int(event.get("seq", 0))
                if seq <= last_seq:
                    continue
                last_seq = seq
                yield _sse_format(event)
                if event.get("type") in {"done", "error"}:
                    return
        finally:
            try:
                await pubsub.unsubscribe(channel)
                await pubsub.close()
            except Exception:  # noqa: BLE001,S110
                pass

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _sse_format(event: dict) -> str:
    event_type = event.get("type", "message")
    data = json.dumps(event, separators=(",", ":"))
    return f"event: {event_type}\ndata: {data}\n\n"
