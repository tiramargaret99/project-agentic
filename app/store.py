import json
import time
from typing import Any

from redis.asyncio import Redis

TASK_KEY = "task:{task_id}"
TASK_EVENTS_KEY = "task:{task_id}:events"
TASK_CHANNEL_KEY = "task:{task_id}:channel"
QUEUE_KEY = "tasks:queue"


def _task_key(task_id: str) -> str:
    return TASK_KEY.format(task_id=task_id)


def _events_key(task_id: str) -> str:
    return TASK_EVENTS_KEY.format(task_id=task_id)


def _channel_key(task_id: str) -> str:
    return TASK_CHANNEL_KEY.format(task_id=task_id)


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int((time.time() % 1) * 1000):03d}Z"


async def create_task(redis: Redis, task: dict[str, Any]) -> None:
    await redis.hset(_task_key(task["id"]), mapping={k: _serialize(v) for k, v in task.items()})


async def get_task(redis: Redis, task_id: str) -> dict[str, Any] | None:
    data = await redis.hgetall(_task_key(task_id))
    if not data:
        return None
    return {k: _deserialize(v) for k, v in data.items()}


async def update_task(redis: Redis, task_id: str, fields: dict[str, Any]) -> None:
    if not fields:
        return
    await redis.hset(_task_key(task_id), mapping={k: _serialize(v) for k, v in fields.items()})


async def enqueue_task(redis: Redis, task_id: str) -> None:
    await redis.rpush(QUEUE_KEY, task_id)


async def dequeue_task(redis: Redis, timeout_seconds: int = 5) -> str | None:
    item = await redis.blpop(QUEUE_KEY, timeout=timeout_seconds)
    if item is None:
        return None
    # redis-py returns (key, value)
    _key, value = item
    return value


async def append_event(redis: Redis, task_id: str, event: dict[str, Any]) -> dict[str, Any]:
    """Append event to history and publish to live channel. Returns event with seq."""
    seq = await redis.incr(f"task:{task_id}:seq")
    enriched = {"seq": seq, **event}
    payload = json.dumps(enriched, separators=(",", ":"))
    await redis.rpush(_events_key(task_id), payload)
    await redis.publish(_channel_key(task_id), payload)
    return enriched


async def list_events(redis: Redis, task_id: str) -> list[dict[str, Any]]:
    items = await redis.lrange(_events_key(task_id), 0, -1)
    return [json.loads(item) for item in items]


async def publish_event(redis: Redis, task_id: str, event: dict[str, Any]) -> dict[str, Any]:
    # alias for clarity
    return await append_event(redis, task_id, event)


def _serialize(value: Any) -> str:
    if value is None:
        return "__NONE__"
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


def _deserialize(value: str) -> Any:
    if value == "__NONE__":
        return None
    # try int
    if value.isdigit() or (value.startswith("-") and value[1:].isdigit()):
        try:
            return int(value)
        except ValueError:
            pass
    # try json for objects/lists
    if value.startswith(("{", "[")):
        try:
            return json.loads(value)
        except Exception:  # noqa: BLE001
            return value
    return value
