import argparse
import asyncio
import csv
import json
import os
import platform
import random
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
RESULTS_DIR = ROOT / "experiments" / "results"


def run_cmd(cmd: list[str], check: bool = True, capture: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, capture_output=capture, text=True, env=env)


def sh(cmd: str, check: bool = True) -> str:
    p = subprocess.run(cmd, shell=True, check=check, capture_output=True, text=True)
    return p.stdout.strip()


def git_commit() -> str:
    try:
        return sh("git rev-parse HEAD")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def docker_version() -> str:
    try:
        return sh("docker version --format '{{.Server.Version}}'")
    except (subprocess.CalledProcessError, FileNotFoundError):
        try:
            return sh("docker version")
        except (subprocess.CalledProcessError, FileNotFoundError):
            return "unknown"


def docker_compose_version() -> str:
    try:
        return sh("docker compose version")
    except (subprocess.CalledProcessError, FileNotFoundError):
        return "unknown"


def machine_info() -> dict[str, Any]:
    info = {
        "nproc": os.cpu_count(),
        "platform": platform.platform(),
        "kernel": platform.release(),
        "python": platform.python_version(),
    }
    # RAM
    try:
        meminfo = Path("/proc/meminfo").read_text()
        for line in meminfo.splitlines():
            if line.startswith("MemTotal:"):
                info["mem_total_kb"] = int(line.split()[1])
                break
    except (OSError, ValueError):
        info["mem_total_kb"] = None
    # Codespaces env
    codespaces = os.environ.get("CODESPACES")
    info["environment"] = "GitHub Codespaces" if codespaces == "true" else os.environ.get("GITHUB_CODESPACES", "unknown")
    info["codespace_name"] = os.environ.get("CODESPACE_NAME", "unknown")
    info["codespaces_machine_type"] = os.environ.get("CODESPACES_MACHINE_TYPE", "unknown")
    return info


def image_digests() -> dict[str, str]:
    digests = {}
    for svc in ["api", "worker", "redis", "nginx"]:
        try:
            # get image id used by service
            img = sh(f"docker compose ps -q {svc} | head -1 | xargs -r docker inspect --format '{{{{.Image}}}}'")
            digests[svc] = img.strip()
        except (subprocess.CalledProcessError, FileNotFoundError, json.JSONDecodeError):
            digests[svc] = "unknown"
    # also record configured images
    try:
        images = sh("docker compose images --format json")
        digests["compose_images_json"] = images[:4000]
    except (subprocess.CalledProcessError, FileNotFoundError):
        digests["compose_images_json"] = "unknown"
    return digests


def verify_limits(expected_cpus: float, expected_mem_mb: int) -> None:
    # Inspect api containers and abort if limits do not match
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


def wait_healthy(timeout_s: int = 120) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            r = httpx.get("http://localhost/healthz", timeout=2.0)
            if r.status_code == 200:
                return
        except (httpx.HTTPError, OSError):
            time.sleep(2)
            continue
        time.sleep(2)
    raise RuntimeError("Stack did not become healthy in time")


def compose_down():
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
    # restart nginx so it re-resolves api replicas
    p2 = subprocess.run(["docker", "compose", "restart", "nginx"], cwd=ROOT, env=e, capture_output=True, text=True, check=False)
    if p2.returncode != 0:
        print(p2.stdout[-1000:])
        print(p2.stderr[-1000:])
        raise RuntimeError("nginx restart failed")
    wait_healthy(timeout_s=150)


def set_algo(algo: str) -> None:
    p = subprocess.run(["bash", "scripts/set_lb.sh", algo], cwd=ROOT, capture_output=True, text=True, check=False)
    print(p.stdout.strip())
    if p.returncode != 0:
        print(p.stderr.strip())
        raise RuntimeError(f"set_lb.sh failed for {algo}")


@dataclass
class RequestResult:
    run_id: str
    algorithm: str
    rep: int
    seq: int
    phase: str  # warmup|measure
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


async def do_one(client: httpx.AsyncClient, sem: asyncio.Semaphore, base_url: str, payload: dict, meta: dict) -> RequestResult:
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
            r = await client.post(f"{base_url}/api/tasks", json=payload, timeout=30.0)
            post_latency_ms = (time.perf_counter() - t0) * 1000.0
            submit_status = r.status_code
            post_served_by = r.headers.get("x-served-by")
            if r.status_code != 202:
                error = f"submit_status_{r.status_code}:{r.text[:200]}"
                task_status = "submit_error"
            else:
                body = r.json()
                task_id = body["id"]
                # open SSE stream
                try:
                    async with client.stream("GET", f"{base_url}/api/tasks/{task_id}/events", timeout=90.0) as resp:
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
                                        error = data.get("error") or data.get("message")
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
        return RequestResult(
            run_id=meta["run_id"],
            algorithm=meta["algorithm"],
            rep=meta["rep"],
            seq=meta["seq"],
            phase=meta["phase"],
            prompt=payload["prompt"][:120],
            steps=payload["steps"],
            task_id=task_id,
            submit_status=submit_status,
            post_latency_ms=post_latency_ms,
            post_served_by=post_served_by,
            events_served_by=events_served_by,
            e2e_latency_ms=e2e_latency_ms,
            task_status=task_status,
            error=error,
            t_submit_start=t0,
            t_done=t_done,
        )


async def run_load(run_meta: dict, rate: float, warmup_s: int, duration_s: int, seed: int, max_inflight: int) -> list[RequestResult]:
    rng = random.Random(seed)
    prompts = [
        "calculate: 12*3+4",
        "calculate: (100-25)/5",
        "summarize: quick check of queue health",
        "calculate: 7*7+1",
        "analyze: short planning task for load balancing demo",
        "calculate: 22/7",
        "report: system status for user request",
        "calculate: 3*(4+5)-2",
    ]
    results: list[RequestResult] = []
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
                await asyncio.sleep(min(0.005, next_send - now))
                continue
            # schedule this request
            phase = "warmup" if now < t_measure_start else "measure"
            seq += 1
            prompt = rng.choice(prompts)
            steps = rng.randint(2, 5)
            payload = {"prompt": prompt, "steps": steps}
            meta = {**run_meta, "seq": seq, "phase": phase}
            tasks.append(asyncio.create_task(do_one(client, sem, "http://localhost", payload, meta)))
            # next arrival (open loop, constant rate)
            next_send += 1.0 / rate
        # wait for in-flight with timeout
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=120)
            for p in pending:
                p.cancel()
            for d in done:
                try:
                    results.append(d.result())
                except (RuntimeError, asyncio.CancelledError, ValueError) as e:
                    # should not happen
                    results.append(RequestResult(
                        run_id=run_meta["run_id"], algorithm=run_meta["algorithm"], rep=run_meta["rep"],
                        seq=-1, phase="unknown", prompt="", steps=0, task_id=None, submit_status=None,
                        post_latency_ms=None, post_served_by=None, events_served_by=None, e2e_latency_ms=None,
                        task_status="internal_error", error=str(e), t_submit_start=0, t_done=None,
                    ))
    # keep only measure phase for analysis files but we save all
    return results


def summarize_results(results: list[RequestResult], meta: dict) -> dict:
    measured = [r for r in results if r.phase == "measure"]
    completed = [r for r in measured if r.task_status == "ok" and r.e2e_latency_ms is not None and r.post_latency_ms is not None]
    failed = [r for r in measured if r.task_status != "ok"]
    post = [r.post_latency_ms for r in completed if r.post_latency_ms is not None]
    e2e = [r.e2e_latency_ms for r in completed if r.e2e_latency_ms is not None]

    def pct(vals, p):
        if not vals:
            return None
        vals = sorted(vals)
        if len(vals) == 1:
            return vals[0]
        k = (len(vals) - 1) * p / 100.0
        f = int(k)
        c = min(f + 1, len(vals) - 1)
        return vals[f] + (vals[c] - vals[f]) * (k - f)

    def s(vals):
        import statistics
        if not vals:
            return {"n": 0, "mean": None, "median": None, "p95": None, "p99": None, "min": None, "max": None, "stdev": None}
        return {
            "n": len(vals),
            "mean": statistics.mean(vals),
            "median": statistics.median(vals),
            "p95": pct(vals, 95),
            "p99": pct(vals, 99),
            "min": min(vals),
            "max": max(vals),
            "stdev": statistics.pstdev(vals) if len(vals) > 1 else 0.0,
        }

    dist: dict[str, int] = {}
    for r in completed:
        k = r.post_served_by or "unknown"
        dist[k] = dist.get(k, 0) + 1

    duration = float(meta["duration_s"])
    summary = {
        "run_id": meta["run_id"],
        "algorithm": meta["algorithm"],
        "rep": meta["rep"],
        "total_measured": len(measured),
        "completed": len(completed),
        "failed": len(failed),
        "throughput_rps": (len(completed) / duration) if duration > 0 else None,
        "post_latency_ms": s(post),
        "e2e_latency_ms": s(e2e),
        "replica_distribution_post": dist,
    }
    return summary


def write_run(run_dir: Path, meta: dict, results: list[RequestResult], summary: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2))
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    with (run_dir / "raw.csv").open("w", newline="") as f:
        fieldnames = list(asdict(results[0]).keys()) if results else []
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in results:
            w.writerow(asdict(r))


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["dry", "full"], default="full")
    p.add_argument("--rate", type=float, default=None, help="requests/sec (open-loop)")
    p.add_argument("--duration", type=int, default=None)
    p.add_argument("--warmup", type=int, default=None)
    p.add_argument("--reps", type=int, default=None)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--api-replicas", type=int, default=3)
    p.add_argument("--worker-replicas", type=int, default=1)
    p.add_argument("--api-cpus", type=float, default=0.5)
    p.add_argument("--api-mem-mb", type=int, default=256)
    p.add_argument("--max-inflight", type=int, default=None)
    return p.parse_args()


def main():
    args = parse_args()
    mode = args.mode
    if mode == "dry":
        rate = args.rate if args.rate is not None else 5.0
        duration = args.duration if args.duration is not None else 15
        warmup = args.warmup if args.warmup is not None else 5
        reps = args.reps if args.reps is not None else 1
        max_inflight = args.max_inflight if args.max_inflight is not None else 32
    else:
        rate = args.rate if args.rate is not None else 8.0
        duration = args.duration if args.duration is not None else 60
        warmup = args.warmup if args.warmup is not None else 15
        reps = args.reps if args.reps is not None else 3
        max_inflight = args.max_inflight if args.max_inflight is not None else 64

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    env = {
        "API_CPUS": str(args.api_cpus),
        "API_MEM": f"{args.api_mem_mb}m",
        "WORKER_CPUS": "0.5",
        "WORKER_MEM": "256m",
        "PLAN_SHORT_MS": "20",
        "PLAN_LONG_MS": "300",
        "PLAN_LONG_RATIO": "0.2",
        "PLAN_SEED": str(args.seed),
        "MOCK_STEP_MIN_MS": "100",
        "MOCK_STEP_MAX_MS": "400",
        "WORKER_CONCURRENCY": "1",
        "REDIS_URL": "redis://redis:6379/0",
    }

    # Build the run order: for each rep, both algorithms in randomised order (fixed seed)
    rng = random.Random(args.seed)
    plan = []
    for rep in range(1, reps + 1):
        algos = ["round_robin", "least_conn"]
        rng.shuffle(algos)
        for algo in algos:
            plan.append((rep, algo))

    print("=== E1 Experiment Plan ===")
    print(json.dumps({
        "mode": mode, "rate_rps": rate, "duration_s": duration, "warmup_s": warmup,
        "reps": reps, "seed": args.seed, "api_replicas": args.api_replicas,
        "worker_replicas": args.worker_replicas, "api_cpus": args.api_cpus,
        "api_mem_mb": args.api_mem_mb, "max_inflight": max_inflight, "plan": plan,
    }, indent=2))

    all_summaries = []
    for rep, algo in plan:
        run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{algo}-rep{rep}-{mode}"
        run_dir = RESULTS_DIR / run_id
        print(f"\n=== RUN {run_id} ===")
        # clean state
        print("  bringing stack down (clean state)...")
        compose_down()
        print("  bringing stack up...")
        compose_up(args.api_replicas, args.worker_replicas, env)
        print("  verifying resource limits...")
        verify_limits(args.api_cpus, args.api_mem_mb)
        print("  setting algorithm...")
        # After compose up we restarted nginx; set algorithm (will reload) to desired state
        set_algo(algo)

        meta = {
            "run_id": run_id,
            "timestamp_utc": datetime.now(UTC).isoformat(),
            "git_commit": git_commit(),
            "algorithm": algo,
            "rep": rep,
            "mode": mode,
            "seed": args.seed,
            "rate_rps": rate,
            "duration_s": duration,
            "warmup_s": warmup,
            "api_replicas": args.api_replicas,
            "worker_replicas": args.worker_replicas,
            "api_cpus": args.api_cpus,
            "api_mem_mb": args.api_mem_mb,
            "worker_cpus": float(env["WORKER_CPUS"]),
            "worker_mem": env["WORKER_MEM"],
            "worker_concurrency": int(env["WORKER_CONCURRENCY"]),
            "plan_short_ms": int(env["PLAN_SHORT_MS"]),
            "plan_long_ms": int(env["PLAN_LONG_MS"]),
            "plan_long_ratio": float(env["PLAN_LONG_RATIO"]),
            "mock_step_min_ms": int(env["MOCK_STEP_MIN_MS"]),
            "mock_step_max_ms": int(env["MOCK_STEP_MAX_MS"]),
            "max_inflight": max_inflight,
            "machine": machine_info(),
            "docker_version": docker_version(),
            "docker_compose_version": docker_compose_version(),
            "images": image_digests(),
            "load_generator": {
                "type": "open-loop-constant-rate",
                "location": "same-codespace-host-process",
                "cpu_limited": False,
                "note": "Generator ran as a host Python process in the same Codespace VM (not CPU-capped). This is recorded as an experiment limitation."
            },
        }

        print(f"  running load: rate={rate} rps, warmup={warmup}s, duration={duration}s ...")
        run_meta = {"run_id": run_id, "algorithm": algo, "rep": rep}
        results = asyncio.run(run_load(run_meta, rate=rate, warmup_s=warmup, duration_s=duration, seed=args.seed + rep * 1000 + (0 if algo == "round_robin" else 1), max_inflight=max_inflight))
        summary = summarize_results(results, meta)
        meta["summary_quick"] = summary
        write_run(run_dir, meta, results, summary)
        print(f"  saved: {run_dir}")
        print(f"  summary: {json.dumps(summary, indent=2)}")
        all_summaries.append(summary)

    # final analysis
    print("\n=== Aggregating results ===")
    analyze_cmd = [sys.executable, str(ROOT / "experiments" / "analyze.py"), "--results-dir", str(RESULTS_DIR), "--out-dir", str(RESULTS_DIR)]
    p = subprocess.run(analyze_cmd, cwd=ROOT, capture_output=True, text=True, check=False)
    print(p.stdout)
    if p.returncode != 0:
        print(p.stderr)
        raise RuntimeError("analyze.py failed")

    print("\n=== DONE ===")
    print(f"Results in: {RESULTS_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
