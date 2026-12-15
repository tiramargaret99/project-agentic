import argparse
import asyncio
import csv
import json
import os
import platform
import random
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = ROOT / "experiments" / "results" / "main"


def sh(cmd: str, check: bool = True) -> str:
    p = subprocess.run(cmd, shell=True, check=check, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise RuntimeError(p.stderr.strip() or p.stdout.strip())
    return p.stdout.strip()


def git_commit() -> str:
    try:
        return sh("git rev-parse HEAD")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def machine_info() -> dict[str, Any]:
    info = {
        "nproc": os.cpu_count(),
        "platform": platform.platform(),
        "kernel": platform.release(),
        "python": platform.python_version(),
    }
    try:
        meminfo = Path("/proc/meminfo").read_text()
        for line in meminfo.splitlines():
            if line.startswith("MemTotal:"):
                info["mem_total_kb"] = int(line.split()[1])
                break
    except (OSError, ValueError):
        info["mem_total_kb"] = None
    info["environment"] = "GitHub Codespaces" if os.environ.get("CODESPACES") == "true" else os.environ.get("GITHUB_CODESPACES", "unknown")
    info["codespace_name"] = os.environ.get("CODESPACE_NAME", "unknown")
    return info


def docker_versions() -> dict[str, str]:
    def v(cmd):
        try:
            return sh(cmd)
        except (subprocess.CalledProcessError, FileNotFoundError):
            return "unknown"
    return {
        "docker_version": v("docker version --format '{{.Server.Version}}'"),
        "docker_compose_version": v("docker compose version"),
    }


def image_digests() -> dict[str, str]:
    digests: dict[str, str] = {}
    for svc in ["api", "worker", "redis", "nginx"]:
        try:
            img = sh(f"docker compose ps -q {svc} | head -1 | xargs -r docker inspect --format '{{{{.Image}}}}'")
            digests[svc] = img.strip() or "unknown"
        except (subprocess.CalledProcessError, FileNotFoundError):
            digests[svc] = "unknown"
    return digests


def verify_limits(expected_cpus: float, expected_mem_mb: int) -> None:
    ids = sh("docker compose ps -q api").splitlines()
    if not ids:
        raise RuntimeError("No api containers found for limit verification")
    expected_nano = int(expected_cpus * 1_000_000_000)
    expected_mem = int(expected_mem_mb * 1024 * 1024)
    for cid in ids:
        inspect = json.loads(sh(f"docker inspect {cid}"))[0]
        nano = inspect["HostConfig"].get("NanoCpus", 0)
        mem = inspect["HostConfig"].get("Memory", 0)
        name = inspect.get("Name", cid)
        print(f"  limit-check {name}: NanoCpus={nano} (expected {expected_nano}), Memory={mem} (expected {expected_mem})")
        if nano != expected_nano:
            raise RuntimeError(f"CPU limit mismatch for {name}: {nano} != {expected_nano}")
        if mem != expected_mem:
            raise RuntimeError(f"Memory limit mismatch for {name}: {mem} != {expected_mem}")
    print("  limit verification: OK")


def wait_healthy(timeout_s: int = 150) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            r = httpx.get("http://localhost/healthz", timeout=2.0)
            if r.status_code == 200:
                return
        except (httpx.HTTPError, OSError):
            pass
        time.sleep(2)
    raise RuntimeError("Stack did not become healthy in time")


def compose_down() -> None:
    subprocess.run(["docker", "compose", "down", "-v", "--remove-orphans"], cwd=ROOT, check=False, capture_output=True, text=True)


def compose_up(api_replicas: int, worker_replicas: int, env: dict[str, str]) -> None:
    e = os.environ.copy()
    e.update(env)
    cmd = ["docker", "compose", "up", "-d", "--build", "--scale", f"api={api_replicas}", "--scale", f"worker={worker_replicas}"]
    print("  up:", " ".join(cmd))
    p = subprocess.run(cmd, cwd=ROOT, env=e, capture_output=True, text=True, check=False)
    if p.returncode != 0:
        print(p.stdout[-2000:])
        print(p.stderr[-2000:])
        raise RuntimeError(f"docker compose up failed: {p.returncode}")
    p2 = subprocess.run(["docker", "compose", "restart", "nginx"], cwd=ROOT, env=e, capture_output=True, text=True, check=False)
    if p2.returncode != 0:
        print(p2.stdout[-1000:])
        print(p2.stderr[-1000:])
        raise RuntimeError("nginx restart failed")
    wait_healthy(timeout_s=180)


def set_algo(algo: str) -> None:
    p = subprocess.run(["bash", "scripts/set_lb.sh", algo], cwd=ROOT, capture_output=True, text=True, check=False)
    print(p.stdout.strip())
    if p.returncode != 0:
        print(p.stderr.strip())
        raise RuntimeError(f"set_lb.sh failed for {algo}")


def queue_len() -> int:
    try:
        out = sh("docker compose exec -T redis redis-cli LLEN tasks:queue")
        return int(out.strip())
    except (subprocess.CalledProcessError, FileNotFoundError, ValueError):
        return -1


@dataclass
class Row:
    run_id: str
    algorithm: str
    rate_target_rps: float
    rep: int
    seq: int
    phase: str
    prompt: str
    steps: int
    task_id: str | None
    submit_status: int | None
    post_latency_ms: float | None
    post_served_by: str | None
    events_served_by: str | None
    e2e_latency_ms: float | None
    task_status: str | None
    error: str | None
    t_submit_start: float
    t_done: float | None


async def do_one(client: httpx.AsyncClient, sem: asyncio.Semaphore, payload: dict, meta: dict) -> Row:
    async with sem:
        t0 = time.perf_counter()
        task_id = None
        submit_status = None
        post_latency_ms = None
        post_served_by = None
        events_served_by = None
        e2e_latency_ms = None
        task_status = None
        error = None
        t_done = None
        try:
            r = await client.post("http://localhost/api/tasks", json=payload, timeout=30.0)
            post_latency_ms = (time.perf_counter() - t0) * 1000.0
            submit_status = r.status_code
            post_served_by = r.headers.get("x-served-by")
            if r.status_code != 202:
                error = f"submit_status_{r.status_code}:{r.text[:200]}"
                task_status = "submit_error"
            else:
                task_id = r.json()["id"]
                try:
                    async with client.stream("GET", f"http://localhost/api/tasks/{task_id}/events", timeout=120.0) as resp:
                        events_served_by = resp.headers.get("x-served-by")
                        if resp.status_code != 200:
                            error = f"sse_status_{resp.status_code}"
                            task_status = "sse_error"
                        else:
                            async for line in resp.aiter_lines():
                                if line.startswith("data: "):
                                    data = json.loads(line[6:])
                                    etype = data.get("type")
                                    if etype == "done":
                                        t_done = time.perf_counter()
                                        e2e_latency_ms = (t_done - t0) * 1000.0
                                        task_status = "ok"
                                        break
                                    if etype == "error":
                                        t_done = time.perf_counter()
                                        e2e_latency_ms = (t_done - t0) * 1000.0
                                        task_status = "task_error"
                                        error = str(data.get("error") or data.get("message"))
                                        break
                            else:
                                task_status = "sse_closed"
                                error = "SSE stream ended without terminal event"
                except (httpx.HTTPError, json.JSONDecodeError, OSError, RuntimeError) as e:
                    error = f"sse_exception:{type(e).__name__}:{e}"
                    task_status = "sse_exception"
        except (httpx.HTTPError, OSError, json.JSONDecodeError) as e:
            post_latency_ms = (time.perf_counter() - t0) * 1000.0 if post_latency_ms is None else post_latency_ms
            error = f"post_exception:{type(e).__name__}:{e}"
            task_status = "post_exception"
        return Row(
            run_id=meta["run_id"], algorithm=meta["algorithm"], rate_target_rps=meta["rate_target_rps"], rep=meta["rep"],
            seq=meta["seq"], phase=meta["phase"], prompt=payload["prompt"][:120], steps=payload["steps"],
            task_id=task_id, submit_status=submit_status, post_latency_ms=post_latency_ms,
            post_served_by=post_served_by, events_served_by=events_served_by, e2e_latency_ms=e2e_latency_ms,
            task_status=task_status, error=error, t_submit_start=t0, t_done=t_done,
        )


async def run_load(run_meta: dict, rate: float, warmup_s: int, duration_s: int, seed: int, max_inflight: int) -> list[Row]:
    rng = random.Random(seed)
    prompts = [
        "calculate: 12*3+4", "calculate: (100-25)/5", "summarize: quick check of queue health",
        "calculate: 7*7+1", "analyze: short planning task for load balancing demo", "calculate: 22/7",
        "report: system status for user request", "calculate: 3*(4+5)-2", "calculate: 99/3+1",
        "analyze: compare options and pick one", "calculate: 18*4-6", "summarize: hello world",
    ]
    results: list[Row] = []
    sem = asyncio.Semaphore(max_inflight)
    t_start = time.perf_counter()
    t_measure_start = t_start + warmup_s
    t_end = t_measure_start + duration_s
    seq = 0
    async with httpx.AsyncClient() as client:
        tasks = []
        next_send = t_start
        while True:
            now = time.perf_counter()
            if now >= t_end:
                break
            if now < next_send:
                await asyncio.sleep(min(0.002, next_send - now))
                continue
            phase = "warmup" if now < t_measure_start else "measure"
            seq += 1
            prompt = rng.choice(prompts)
            steps = rng.randint(2, 5)
            payload = {"prompt": prompt, "steps": steps}
            meta = {**run_meta, "seq": seq, "phase": phase}
            tasks.append(asyncio.create_task(do_one(client, sem, payload, meta)))
            next_send += 1.0 / rate
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=180)
            for p in pending:
                p.cancel()
            for d in done:
                try:
                    results.append(d.result())
                except (RuntimeError, asyncio.CancelledError, ValueError) as e:
                    results.append(Row(run_id=run_meta["run_id"], algorithm=run_meta["algorithm"], rate_target_rps=run_meta["rate_target_rps"],
                                       rep=run_meta["rep"], seq=-1, phase="unknown", prompt="", steps=0, task_id=None,
                                       submit_status=None, post_latency_ms=None, post_served_by=None, events_served_by=None,
                                       e2e_latency_ms=None, task_status="internal_error", error=str(e), t_submit_start=0, t_done=None))
    return results

def percentile(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p / 100.0
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def mean(vals: list[float]) -> float | None:
    return (sum(vals) / len(vals)) if vals else None


def summarize(results: list[Row], meta: dict) -> dict:
    measured = [r for r in results if r.phase == "measure"]
    warmup = [r for r in results if r.phase == "warmup"]
    ok = [r for r in measured if r.task_status == "ok" and r.post_latency_ms is not None and r.e2e_latency_ms is not None]
    failed = [r for r in measured if r.task_status != "ok"]
    post = [float(r.post_latency_ms) for r in ok if r.post_latency_ms is not None]
    e2e = [float(r.e2e_latency_ms) for r in ok if r.e2e_latency_ms is not None]
    dist: dict[str, int] = {}
    for r in ok:
        k = r.post_served_by or "unknown"
        dist[k] = dist.get(k, 0) + 1
    counts = list(dist.values())
    cv = None
    max_min = None
    if counts and mean(counts) and len(counts) > 1:
        m = mean(counts)
        assert m is not None
        var = sum((x - m) ** 2 for x in counts) / len(counts)
        cv = (var ** 0.5) / m
        max_min = (max(counts) / min(counts)) if min(counts) > 0 else None
    elif len(counts) == 1:
        cv = 0.0
        max_min = 1.0

    # achieved arrival rate in measured window: count of measured submissions / measured duration
    # (submissions attempted, regardless of outcome, in the measured window)
    duration = float(meta["duration_s"])
    achieved_rps = (len(measured) / duration) if duration > 0 else None
    # also compute based on actual submit timestamps
    tstarts = [r.t_submit_start for r in measured]
    achieved_rps_span = None
    if len(tstarts) >= 2:
        span = max(tstarts) - min(tstarts)
        if span > 0:
            achieved_rps_span = (len(tstarts) - 1) / span

    def s(vals: list[float]) -> dict:
        return {
            "n": len(vals), "mean": mean(vals), "p50": percentile(vals, 50), "p95": percentile(vals, 95), "p99": percentile(vals, 99),
            "min": min(vals) if vals else None, "max": max(vals) if vals else None,
        }

    return {
        "run_id": meta["run_id"],
        "algorithm": meta["algorithm"],
        "rate_target_rps": meta["rate_rps"],
        "rep": meta["rep"],
        "duration_s": duration,
        "warmup_s": meta["warmup_s"],
        "total_all": len(results),
        "total_warmup": len(warmup),
        "total_measured": len(measured),
        "completed": len(ok),
        "failed": len(failed),
        "timeouts": len([r for r in measured if r.task_status in {"sse_exception", "post_exception"} and "Timeout" in str(r.error)]),
        "achieved_rps_window": achieved_rps,
        "achieved_rps_span": achieved_rps_span,
        "throughput_rps": (len(ok) / duration) if duration > 0 else None,
        "post_latency_ms": s(post),
        "e2e_latency_ms": s(e2e),
        "replica_distribution_post": dist,
        "replica_cv": cv,
        "replica_max_min_ratio": max_min,
    }


def write_run(run_dir: Path, meta: dict, results: list[Row], summary: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2))
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    fieldnames = list(asdict(results[0]).keys()) if results else list(Row.__annotations__.keys())
    with (run_dir / "raw.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in results:
            w.writerow(asdict(r))


def base_env(seed: int) -> dict[str, str]:
    return {
        "API_CPUS": "0.3",
        "API_MEM": "256m",
        "WORKER_CPUS": "0.3",
        "WORKER_MEM": "256m",
        "PLAN_SHORT_MS": "20",
        "PLAN_LONG_MS": "400",
        "PLAN_LONG_RATIO": "0.2",
        "PLAN_SEED": str(seed),
        "MOCK_STEP_MIN_MS": "50",
        "MOCK_STEP_MAX_MS": "150",
        "WORKER_CONCURRENCY": "32",
        "REDIS_URL": "redis://redis:6379/0",
    }


def meta_common(run_id: str, algo: str, rep: int, rate: float, warmup: int, duration: int, seed: int, max_inflight: int, mode: str, note: str) -> dict:
    m = {
        "run_id": run_id,
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "git_commit": git_commit(),
        "algorithm": algo,
        "rep": rep,
        "mode": mode,
        "seed": seed,
        "rate_rps": rate,
        "duration_s": duration,
        "warmup_s": warmup,
        "api_replicas": 3,
        "worker_replicas": 1,
        "api_cpus": 0.3,
        "api_mem_mb": 256,
        "worker_cpus": 0.3,
        "worker_mem": "256m",
        "worker_concurrency": 32,
        "plan_short_ms": 20,
        "plan_long_ms": 400,
        "plan_long_ratio": 0.2,
        "mock_step_min_ms": 50,
        "mock_step_max_ms": 150,
        "max_inflight": max_inflight,
        "machine": machine_info(),
        **docker_versions(),
        "images": image_digests(),
        "load_generator": {
            "type": "open-loop-constant-rate",
            "location": "same-codespace-host-process",
            "cpu_limited": "taskset-0.5cpu-attempted",
            "note": note,
        },
    }
    return m


def ensure_stack(env: dict[str, str]) -> None:
    compose_down()
    compose_up(3, 1, env)
    verify_limits(0.3, 256)


def run_one(algo: str, rate: float, rep: int, warmup: int, duration: int, seed: int, max_inflight: int, mode: str) -> dict:
    run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{algo}-r{rate}-rep{rep}-{mode}"
    run_dir = RESULTS_DIR / run_id
    print(f"\n=== RUN {run_id} ===")
    env = base_env(seed)
    ensure_stack(env)
    set_algo(algo)
    note = "Load generator ran in same Codespace host process; limited via taskset -c 0 when available (best-effort 0.5 of 2 vCPU)."
    meta = meta_common(run_id, algo, rep, rate, warmup, duration, seed, max_inflight, mode, note)
    # queue probe before
    q_before = queue_len()
    run_meta = {"run_id": run_id, "algorithm": algo, "rep": rep, "rate_target_rps": rate}
    results = asyncio.run(run_load(run_meta, rate=rate, warmup_s=warmup, duration_s=duration, seed=seed + rep * 10000 + int(rate * 10), max_inflight=max_inflight))
    q_after = queue_len()
    summary = summarize(results, meta)
    summary["queue_len_before"] = q_before
    summary["queue_len_after"] = q_after
    meta["queue_len_before"] = q_before
    meta["queue_len_after"] = q_after
    meta["summary_quick"] = summary
    write_run(run_dir, meta, results, summary)
    print(f"  saved {run_dir}")
    print("  " + json.dumps({k: summary[k] for k in ["algorithm","rate_target_rps","rep","total_measured","completed","failed","timeouts","achieved_rps_window","throughput_rps","replica_cv"]}, indent=2))
    print(f"  post_p95={summary['post_latency_ms']['p95']} post_p99={summary['post_latency_ms']['p99']} e2e_p95={summary['e2e_latency_ms']['p95']}")
    return summary

def calibrate(args) -> dict:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    env = base_env(args.seed)
    ensure_stack(env)
    set_algo("round_robin")
    # ramp rates
    rates = [4, 6, 8, 10, 12, 14, 16]
    calib = []
    capacity = 0.0
    for rate in rates:
        run_id = f"calib-{datetime.now(UTC).strftime('%H%M%S')}-r{rate}"
        run_meta = {"run_id": run_id, "algorithm": "round_robin", "rep": 0, "rate_target_rps": rate}
        print(f"\n--- CALIB rate={rate} rps ---")
        results = asyncio.run(run_load(run_meta, rate=rate, warmup_s=5, duration_s=15, seed=args.seed + int(rate*100), max_inflight=128))
        meta = {"run_id": run_id, "algorithm": "round_robin", "rate_rps": rate, "duration_s": 15, "warmup_s": 5, "rep": 0}
        summary = summarize(results, meta)
        post_p95 = summary["post_latency_ms"]["p95"] or 999999
        failures = summary["failed"]
        ok = (failures == 0 and post_p95 < 1000.0)
        row = {"rate_rps": rate, "completed": summary["completed"], "failed": failures, "post_p95_ms": post_p95, "post_p99_ms": summary["post_latency_ms"]["p99"], "achieved_rps": summary["achieved_rps_window"], "throughput_rps": summary["throughput_rps"], "pass_rule": ok}
        calib.append(row)
        print("  ", json.dumps(row))
        if ok:
            capacity = float(rate)
        else:
            # stop at first failure to save time
            break
    # if we passed all, capacity is last
    low = round((0.5 * capacity) * 2) / 2
    high = round((0.8 * capacity) * 2) / 2
    # ensure below capacity and sensible
    if high >= capacity:
        high = max(0.5, capacity - 0.5)
    if low <= 0:
        low = 0.5
    out = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "git_commit": git_commit(),
        "rule": "CAPACITY = highest probed rate with failed==0 and POST p95 < 1000 ms (round_robin, 3 api replicas, API_CPUS=0.3). Ramp stopped at first failing rate.",
        "rates_probed": calib,
        "capacity_rps": capacity,
        "LOW_rps": low,
        "HIGH_rps": high,
        "notes": "Open-loop probe, 5s warmup + 15s measure, seed-fixed. Load generator on same host (taskset best-effort)."
    }
    (RESULTS_DIR / "calibration.json").write_text(json.dumps(out, indent=2))
    print("\nCALIBRATION RESULT:")
    print(json.dumps(out, indent=2))
    return out


def run_main(args) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    calib_path = RESULTS_DIR / "calibration.json"
    if not calib_path.exists():
        raise RuntimeError("calibration.json missing - run --calibrate first")
    calib = json.loads(calib_path.read_text())
    low = float(calib["LOW_rps"])
    high = float(calib["HIGH_rps"])
    reps = args.reps
    duration = args.duration
    warmup = args.warmup
    seed = args.seed
    max_inflight = args.max_inflight

    # dry-run time estimate with 1 run
    print("\n=== DRY-RUN ESTIMATE (1 run) ===")
    t0 = time.time()
    run_one("round_robin", low, 0, warmup=5, duration=10, seed=seed, max_inflight=max_inflight, mode="estimate")
    one_run_s = time.time() - t0
    # each run does compose down/up+build? build cached after first; but down/up still ~40s.
    # estimate: one_run_s * (4 cells * reps) with some overhead
    total_runs = 4 * reps
    est_min = (one_run_s * total_runs) / 60.0
    print(f"ESTIMATE: one_run_s={one_run_s:.1f}s total_runs={total_runs} est_min={est_min:.1f}")
    decision = {"one_run_s": one_run_s, "planned_total_runs": total_runs, "planned_reps": reps, "planned_duration_s": duration, "est_min": est_min}
    if est_min > 40:
        # reduce reps to 4, then duration
        if reps > 4:
            reps = 4
            total_runs = 4 * reps
            est_min = (one_run_s * total_runs) / 60.0
            decision["reduction"] = "reduced reps from 5 to 4 because estimated time exceeded 40 min"
        decision["final_reps"] = reps
        decision["final_est_min"] = est_min
        if est_min > 40:
            duration = 30
            decision["reduction2"] = "reduced duration to 30s because still over 40 min"
            decision["final_duration_s"] = duration
    else:
        decision["reduction"] = "none"
        decision["final_reps"] = reps
        decision["final_duration_s"] = duration
    (RESULTS_DIR / "plan_decision.json").write_text(json.dumps(decision, indent=2))
    print("PLAN DECISION:", json.dumps(decision, indent=2))

    rng = random.Random(seed)
    plan = []
    for rep in range(1, reps + 1):
        cells = [("round_robin", low), ("round_robin", high), ("least_conn", low), ("least_conn", high)]
        rng.shuffle(cells)
        for algo, rate in cells:
            plan.append((rep, algo, rate))
    (RESULTS_DIR / "run_plan.json").write_text(json.dumps({"seed": seed, "low": low, "high": high, "reps": reps, "duration_s": duration, "warmup_s": warmup, "plan": plan, "decision": decision}, indent=2))
    print(f"\n=== MAIN PLAN: {len(plan)} runs ===")
    print(json.dumps(plan))

    summaries = []
    for rep, algo, rate in plan:
        try:
            summary = run_one(algo, rate, rep, warmup=warmup, duration=duration, seed=seed, max_inflight=max_inflight, mode="main")
            summaries.append(summary)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as e:
            print(f"RUN FAILED: algo={algo} rate={rate} rep={rep} err={e}")
            # record failure and continue
            summaries.append({"algorithm": algo, "rate_target_rps": rate, "rep": rep, "error": str(e)})
    (RESULTS_DIR / "all_summaries.json").write_text(json.dumps(summaries, indent=2))
    print("\n=== MAIN COMPLETE ===")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--calibrate", action="store_true")
    ap.add_argument("--main", action="store_true")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--duration", type=int, default=40)
    ap.add_argument("--warmup", type=int, default=10)
    ap.add_argument("--max-inflight", type=int, default=256)
    args = ap.parse_args()
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    if args.calibrate:
        calibrate(args)
    if args.main:
        run_main(args)
    if not args.calibrate and not args.main:
        print("Specify --calibrate and/or --main")


if __name__ == "__main__":
    main()
