import argparse
import csv
import json
import math
import statistics
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


def read_runs(results_dir: Path) -> list[dict]:
    runs = []
    for meta_path in sorted(results_dir.glob("*/meta.json")):
        run_dir = meta_path.parent
        summary_path = run_dir / "summary.json"
        raw_path = run_dir / "raw.csv"
        if not summary_path.exists() or not raw_path.exists():
            continue
        meta = json.loads(meta_path.read_text())
        summary = json.loads(summary_path.read_text())
        rows = []
        with raw_path.open() as f:
            rows.extend(csv.DictReader(f))
        runs.append({"meta": meta, "summary": summary, "rows": rows, "dir": str(run_dir)})
    return runs


def percentile(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    if len(values) == 1:
        return values[0]
    vals = sorted(values)
    k = (len(vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return vals[int(k)]
    return vals[f] + (vals[c] - vals[f]) * (k - f)


def stats(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "mean": None, "median": None, "p95": None, "p99": None, "min": None, "max": None, "stdev": None}
    return {
        "n": len(values),
        "mean": statistics.mean(values),
        "median": statistics.median(values),
        "p95": percentile(values, 95),
        "p99": percentile(values, 99),
        "min": min(values),
        "max": max(values),
        "stdev": statistics.pstdev(values) if len(values) > 1 else 0.0,
    }


def to_float(v):
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def aggregate(runs: list[dict]) -> list[dict]:
    by_algo: dict[str, dict] = {}
    for run in runs:
        meta = run["meta"]
        algo = meta["algorithm"]
        by_algo.setdefault(algo, {"post": [], "e2e": [], "failures": 0, "total": 0, "completed": 0, "duration_s": [], "replica_counts": {}, "all_post": [], "all_e2e": []})
        bucket = by_algo[algo]
        for row in run["rows"]:
            # only measured phase for stats
            if row.get("phase") != "measure":
                continue
            bucket["total"] += 1
            post = to_float(row.get("post_latency_ms"))
            e2e = to_float(row.get("e2e_latency_ms"))
            status = (row.get("task_status") or "").strip()
            ok = status == "ok" and post is not None and e2e is not None
            if ok:
                bucket["post"].append(post)
                bucket["e2e"].append(e2e)
                bucket["all_post"].append(post)
                bucket["all_e2e"].append(e2e)
                bucket["completed"] += 1
                replica = (row.get("post_served_by") or "unknown").strip() or "unknown"
                bucket["replica_counts"][replica] = bucket["replica_counts"].get(replica, 0) + 1
            else:
                bucket["failures"] += 1
        bucket["duration_s"].append(float(meta.get("duration_s", 0)))

    out = []
    for algo, b in sorted(by_algo.items()):
        post_s = stats(b["post"])
        e2e_s = stats(b["e2e"])
        measured_window = sum(b["duration_s"])
        throughput = (b["completed"] / measured_window) if measured_window > 0 else None
        counts = b["replica_counts"]
        count_vals = list(counts.values()) if counts else []
        mean_c = statistics.mean(count_vals) if count_vals else 0.0
        cv = (statistics.pstdev(count_vals) / mean_c) if mean_c > 0 and len(count_vals) > 1 else 0.0
        max_min_ratio = (max(count_vals) / min(count_vals)) if count_vals and min(count_vals) > 0 else None
        out.append({
            "algorithm": algo,
            "runs": len(b["duration_s"]),
            "requests_total": b["total"],
            "requests_completed": b["completed"],
            "requests_failed": b["failures"],
            "throughput_rps": throughput,
            "post_mean_ms": post_s["mean"],
            "post_median_ms": post_s["median"],
            "post_p95_ms": post_s["p95"],
            "post_p99_ms": post_s["p99"],
            "post_min_ms": post_s["min"],
            "post_max_ms": post_s["max"],
            "post_stdev_ms": post_s["stdev"],
            "e2e_mean_ms": e2e_s["mean"],
            "e2e_median_ms": e2e_s["median"],
            "e2e_p95_ms": e2e_s["p95"],
            "e2e_p99_ms": e2e_s["p99"],
            "e2e_min_ms": e2e_s["min"],
            "e2e_max_ms": e2e_s["max"],
            "e2e_stdev_ms": e2e_s["stdev"],
            "replica_distribution": counts,
            "replica_cv": cv,
            "replica_max_min_ratio": max_min_ratio,
            "_post_values": b["post"],
            "_e2e_values": b["e2e"],
        })
    return out


def write_summary_csv(rows: list[dict], path: Path) -> None:
    fieldnames = [
        "algorithm", "runs", "requests_total", "requests_completed", "requests_failed", "throughput_rps",
        "post_mean_ms", "post_median_ms", "post_p95_ms", "post_p99_ms", "post_min_ms", "post_max_ms", "post_stdev_ms",
        "e2e_mean_ms", "e2e_median_ms", "e2e_p95_ms", "e2e_p99_ms", "e2e_min_ms", "e2e_max_ms", "e2e_stdev_ms",
        "replica_cv", "replica_max_min_ratio", "replica_distribution",
    ]
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for row in rows:
            r = dict(row)
            r["replica_distribution"] = json.dumps(row["replica_distribution"], sort_keys=True)
            for k in fieldnames:
                v = r.get(k)
                if isinstance(v, float):
                    r[k] = f"{v:.3f}"
            w.writerow({k: r.get(k) for k in fieldnames})


def plot_latency_distribution(agg: list[dict], out_dir: Path) -> None:
    # Chart 1: latency distribution (box plot) per algorithm for POST and E2E
    fig, axes = plt.subplots(1, 2, figsize=(12, 5))
    algos = [a["algorithm"] for a in agg]
    colors = ["#4285F4", "#EA4335", "#34A853", "#FBBC05"]
    for ax, key, title in [
        (axes[0], "_post_values", "POST latency (ms)"),
        (axes[1], "_e2e_values", "End-to-end latency (ms)"),
    ]:
        data = [a[key] for a in agg]
        # filter empty
        plot_data = [d if d else [0] for d in data]
        bp = ax.boxplot(plot_data, tick_labels=algos, patch_artist=True, showfliers=False)
        for patch, color in zip(bp["boxes"], colors):
            patch.set_facecolor(color)
            patch.set_alpha(0.6)
        ax.set_title(title)
        ax.set_ylabel("ms")
        ax.grid(axis="y", alpha=0.3)
    fig.suptitle("Latency distribution by algorithm (outliers hidden)")
    fig.tight_layout()
    fig.savefig(out_dir / "chart_latency_distribution.png", dpi=150)
    plt.close(fig)


def plot_replica_distribution(agg: list[dict], out_dir: Path) -> None:
    # Chart 2: requests per replica per algorithm
    all_replicas = sorted({r for a in agg for r in a["replica_distribution"]})
    if not all_replicas:
        all_replicas = ["none"]
    algos = [a["algorithm"] for a in agg]
    x = list(range(len(all_replicas)))
    width = 0.35
    fig, ax = plt.subplots(figsize=(10, 5))
    colors = ["#4285F4", "#EA4335"]
    for i, algo in enumerate(algos):
        counts = [agg[i]["replica_distribution"].get(r, 0) for r in all_replicas]
        offset = (i - (len(algos) - 1) / 2) * width
        bars = ax.bar([p + offset for p in x], counts, width=width, label=algo, color=colors[i % len(colors)], alpha=0.8)
        for bar, val in zip(bars, counts):
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height(), str(val), ha="center", va="bottom", fontsize=8)
    ax.set_xticks(x)
    ax.set_xticklabels(all_replicas, rotation=20, ha="right", fontsize=8)
    ax.set_ylabel("Requests (completed, measured window)")
    ax.set_title("Load distribution across API replicas")
    ax.legend()
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(out_dir / "chart_distribution.png", dpi=150)
    plt.close(fig)


def plot_p95_p99(agg: list[dict], out_dir: Path) -> None:
    # Chart 3: p95/p99 bars
    labels = ["POST p95", "POST p99", "E2E p95", "E2E p99"]
    algos = [a["algorithm"] for a in agg]
    x = list(range(len(labels)))
    width = 0.35
    fig, ax = plt.subplots(figsize=(10, 5))
    colors = ["#34A853", "#FBBC05"]
    for i, a in enumerate(agg):
        vals = [a["post_p95_ms"] or 0, a["post_p99_ms"] or 0, a["e2e_p95_ms"] or 0, a["e2e_p99_ms"] or 0]
        offset = (i - (len(algos) - 1) / 2) * width
        bars = ax.bar([p + offset for p in x], vals, width=width, label=a["algorithm"], color=colors[i % len(colors)], alpha=0.8)
        for bar, val in zip(bars, vals):
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height(), f"{val:.1f}", ha="center", va="bottom", fontsize=8)
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_ylabel("ms")
    ax.set_title("p95 / p99 latency comparison")
    ax.legend()
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(out_dir / "chart_p95_p99.png", dpi=150)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--results-dir", default="experiments/results")
    parser.add_argument("--out-dir", default="experiments/results")
    args = parser.parse_args()

    results_dir = Path(args.results_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    runs = read_runs(results_dir)
    if not runs:
        print("No runs found in", results_dir)
        return

    agg = aggregate(runs)
    summary_csv = out_dir / "summary.csv"
    write_summary_csv(agg, summary_csv)
    print(f"Wrote {summary_csv}")

    plot_latency_distribution(agg, out_dir)
    plot_replica_distribution(agg, out_dir)
    plot_p95_p99(agg, out_dir)

    # JSON without internal arrays
    public = []
    for a in agg:
        public.append({k: v for k, v in a.items() if not k.startswith("_")})
    (out_dir / "aggregate_summary.json").write_text(json.dumps(public, indent=2))
    print(f"Wrote charts to {out_dir}")
    for p in sorted(out_dir.glob("chart_*.png")):
        print(" -", p.name)


if __name__ == "__main__":
    main()
