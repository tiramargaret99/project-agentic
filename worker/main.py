import asyncio
import logging
import signal
import socket

from redis.asyncio import Redis

from app.calculator import maybe_calculate
from app.config import settings
from app.store import append_event, dequeue_task, get_task, now_iso, update_task

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("worker")


def _tool_current_time() -> str:
    return now_iso()


def _run_tools(prompt: str) -> list[str]:
    outputs: list[str] = []
    calc = maybe_calculate(prompt)
    if calc is not None:
        outputs.append(f"calculator: {calc}")
    outputs.append(f"current_time: {_tool_current_time()}")
    return outputs


async def process_task(redis: Redis, task_id: str) -> None:
    task = await get_task(redis, task_id)
    if task is None:
        logger.warning("task %s not found", task_id)
        return

    hostname = socket.gethostname()
    started_at = now_iso()
    await update_task(redis, task_id, {"status": "running", "started_at": started_at})
    await append_event(
        redis,
        task_id,
        {
            "type": "started",
            "task_id": task_id,
            "ts": started_at,
            "worker": hostname,
            "message": "Task started",
        },
    )

    prompt = str(task.get("prompt", ""))
    total_steps = int(task.get("steps", 3))
    total_steps = max(1, min(8, total_steps))

    try:
        tool_outputs = _run_tools(prompt)
        for i, tool_output in enumerate(tool_outputs):
            await append_event(
                redis,
                task_id,
                {
                    "type": "step",
                    "task_id": task_id,
                    "ts": now_iso(),
                    "step": i + 1,
                    "total_steps": total_steps,
                    "tool": tool_output.split(":", 1)[0],
                    "message": tool_output,
                },
            )

        # Simulate remaining agent reasoning steps
        remaining = max(0, total_steps - len(tool_outputs))
        for i in range(remaining):
            delay_ms = _step_delay_ms(task_id, i, total_steps)
            await asyncio.sleep(delay_ms / 1000.0)
            await append_event(
                redis,
                task_id,
                {
                    "type": "step",
                    "task_id": task_id,
                    "ts": now_iso(),
                    "step": len(tool_outputs) + i + 1,
                    "total_steps": total_steps,
                    "tool": "reasoning",
                    "message": f"Reasoning step {i + 1}/{remaining} for: {prompt[:80]}",
                },
            )

        # If tools already covered all steps, still do a small sleep to simulate work
        if remaining == 0:
            delay_ms = _step_delay_ms(task_id, 0, total_steps)
            await asyncio.sleep(delay_ms / 1000.0)

        result = _build_result(prompt, tool_outputs, total_steps)
        finished_at = now_iso()
        await update_task(
            redis,
            task_id,
            {"status": "done", "result": result, "finished_at": finished_at},
        )
        await append_event(
            redis,
            task_id,
            {
                "type": "done",
                "task_id": task_id,
                "ts": finished_at,
                "worker": hostname,
                "result": result,
                "message": "Task completed",
            },
        )
        logger.info("task %s done", task_id)
    except Exception as exc:
        finished_at = now_iso()
        err = f"{type(exc).__name__}: {exc}"
        await update_task(
            redis,
            task_id,
            {"status": "failed", "error": err, "finished_at": finished_at},
        )
        await append_event(
            redis,
            task_id,
            {
                "type": "error",
                "task_id": task_id,
                "ts": finished_at,
                "worker": hostname,
                "error": err,
                "message": "Task failed",
            },
        )
        logger.exception("task %s failed", task_id)


def _step_delay_ms(task_id: str, step_index: int, total_steps: int) -> int:
    # Deterministic per task/step but within configured range.
    import hashlib

    lo = min(settings.mock_step_min_ms, settings.mock_step_max_ms)
    hi = max(settings.mock_step_min_ms, settings.mock_step_max_ms)
    if hi == lo:
        return lo
    material = f"{settings.plan_seed}|{task_id}|{step_index}|{total_steps}".encode()
    n = int(hashlib.sha256(material).hexdigest()[:8], 16)
    return lo + (n % (hi - lo + 1))


def _build_result(prompt: str, tool_outputs: list[str], steps: int) -> str:
    summary = prompt.strip()
    if len(summary) > 120:
        summary = summary[:117] + "..."
    tools_part = "; ".join(tool_outputs) if tool_outputs else "no tools used"
    return f"Completed {steps} step(s) for prompt: '{summary}'. Tools: {tools_part}"


async def run_worker() -> None:
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    hostname = socket.gethostname()
    concurrency = max(1, int(settings.worker_concurrency))
    logger.info("worker starting host=%s concurrency=%s", hostname, concurrency)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _handle_signal() -> None:
        logger.info("shutdown signal received")
        stop_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _handle_signal)
        except NotImplementedError:
            pass

    async def worker_loop(worker_id: int) -> None:
        while not stop_event.is_set():
            try:
                task_id = await dequeue_task(redis, timeout_seconds=2)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("worker-%s dequeue error", worker_id)
                await asyncio.sleep(1)
                continue
            if task_id is None:
                continue
            logger.info("worker-%s picked task %s", worker_id, task_id)
            try:
                await process_task(redis, task_id)
            except Exception:
                logger.exception("worker-%s unexpected error for task %s", worker_id, task_id)

    tasks = [asyncio.create_task(worker_loop(i)) for i in range(concurrency)]
    await stop_event.wait()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await redis.aclose()
    logger.info("worker stopped")


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
