import argparse
import json
import random
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


def load_runs(results_dir: Path) -> pd.DataFrame:
    rows = []
    for p in sorted(results_dir.glob("*/summary.json")):
        if p.parent.name.startswith("calib-"):
            continue
        d = json.loads(p.read_text())
        if d.get("mode") == "estimate":
            continue
        # flatten
        rows.append({
            "run_id": d["run_id"],
            "algorithm": d["algorithm"],
            "rate_target_rps": float(d["rate_target_rps"]),
            "rep": int(d["rep"]),
            "completed": d["completed"],
            "failed": d["failed"],
            "timeouts": d.get("timeouts", 0),
            "total_measured": d["total_measured"],
            "achieved_rps_window": d.get("achieved_rps_window"),
            "throughput_rps": d.get("throughput_rps"),
            "post_p50_ms": d["post_latency_ms"]["p50"],
            "post_p95_ms": d["post_latency_ms"]["p95"],
            "post_p99_ms": d["post_latency_ms"]["p99"],
            "post_mean_ms": d["post_latency_ms"]["mean"],
            "e2e_p50_ms": d["e2e_latency_ms"]["p50"],
            "e2e_p95_ms": d["e2e_latency_ms"]["p95"],
            "e2e_p99_ms": d["e2e_latency_ms"]["p99"],
            "e2e_mean_ms": d["e2e_latency_ms"]["mean"],
            "replica_cv": d.get("replica_cv"),
            "replica_max_min_ratio": d.get("replica_max_min_ratio"),
            "replica_distribution": json.dumps(d.get("replica_distribution_post", {}), sort_keys=True),
        })
    return pd.DataFrame(rows)


def permutation_test_diff_means(a: list[float], b: list[float], n_perm: int = 252, seed: int = 42) -> dict:
    # two-sided exact/random permutation test on difference of means (a - b)
    rng = random.Random(seed)
    obs = float(np.mean(a) - np.mean(b))
    combined = list(a) + list(b)
    n = len(a)
    # for n=5,5 total 252 combinations; enumerate exactly if small
    from itertools import combinations
    all_idx = list(combinations(range(len(combined)), n))
    if len(all_idx) <= 2000:
        perms = all_idx
        exact = True
    else:
        # sample
        perms = [tuple(sorted(rng.sample(range(len(combined)), n))) for _ in range(n_perm)]
        exact = False
    count = 0
    diffs = []
    for idx in perms:
        idx_set = set(idx)
        g1 = [combined[i] for i in range(len(combined)) if i in idx_set]
        g2 = [combined[i] for i in range(len(combined)) if i not in idx_set]
        d = float(np.mean(g1) - np.mean(g2))
        diffs.append(d)
        if abs(d) >= abs(obs) - 1e-12:
            count += 1
    pval = count / len(perms)
    return {"observed_diff_mean_a_minus_b": obs, "p_value_two_sided": pval, "n_permutations": len(perms), "exact": exact}


def bootstrap_ci_diff_means(a: list[float], b: list[float], n_boot: int = 10000, seed: int = 42, ci: float = 0.95) -> dict:
    rng = np.random.default_rng(seed)
    a = np.array(a, dtype=float)
    b = np.array(b, dtype=float)
    boots = []
    for _ in range(n_boot):
        sa = rng.choice(a, size=len(a), replace=True)
        sb = rng.choice(b, size=len(b), replace=True)
        boots.append(float(np.mean(sa) - np.mean(sb)))
    lo = float(np.quantile(boots, (1 - ci) / 2))
    hi = float(np.quantile(boots, 1 - (1 - ci) / 2))
    return {"ci_level": ci, "ci_low": lo, "ci_high": hi, "n_boot": n_boot}


def make_stats(df: pd.DataFrame, out_dir: Path) -> pd.DataFrame:
    metrics = ["post_p50_ms", "post_p95_ms", "post_p99_ms", "e2e_p95_ms", "throughput_rps", "replica_cv"]
    rows = []
    for (rate, algo), g in df.groupby(["rate_target_rps", "algorithm"]):
        row = {"rate_target_rps": rate, "algorithm": algo, "n_runs": len(g)}
        for m in metrics:
            vals = g[m].dropna().astype(float)
            row[f"{m}_mean"] = vals.mean() if len(vals) else None
            row[f"{m}_sd"] = vals.std(ddof=1) if len(vals) > 1 else (0.0 if len(vals) == 1 else None)
            row[f"{m}_median"] = vals.median() if len(vals) else None
            row[f"{m}_min"] = vals.min() if len(vals) else None
            row[f"{m}_max"] = vals.max() if len(vals) else None
        rows.append(row)
    stats_df = pd.DataFrame(rows).sort_values(["rate_target_rps", "algorithm"])
    stats_df.to_csv(out_dir / "summary_main.csv", index=False)

    # statistical tests per rate
    test_rows = []
    for rate, g in df.groupby("rate_target_rps"):
        for metric in ["post_p95_ms", "post_p99_ms", "replica_cv"]:
            a = g[g["algorithm"] == "least_conn"][metric].dropna().astype(float).tolist()
            b = g[g["algorithm"] == "round_robin"][metric].dropna().astype(float).tolist()
            if len(a) < 2 or len(b) < 2:
                continue
            perm = permutation_test_diff_means(a, b, seed=42)
            boot = bootstrap_ci_diff_means(a, b, seed=42)
            test_rows.append({
                "rate_target_rps": rate,
                "metric": metric,
                "group_a": "least_conn",
                "group_b": "round_robin",
                "n_a": len(a),
                "n_b": len(b),
                "mean_a": float(np.mean(a)),
                "mean_b": float(np.mean(b)),
                "diff_mean_a_minus_b": perm["observed_diff_mean_a_minus_b"],
                "p_value_two_sided_permutation": perm["p_value_two_sided"],
                "permutation_n": perm["n_permutations"],
                "permutation_exact": perm["exact"],
                "bootstrap_95ci_low": boot["ci_low"],
                "bootstrap_95ci_high": boot["ci_high"],
                "bootstrap_n": boot["n_boot"],
            })
    tests_df = pd.DataFrame(test_rows)
    tests_df.to_csv(out_dir / "stats_main.csv", index=False)
    return stats_df, tests_df


def plot_p95(df: pd.DataFrame, out_dir: Path) -> None:
    fig, ax = plt.subplots(figsize=(9, 5))
    rates = sorted(df["rate_target_rps"].unique())
    algos = ["round_robin", "least_conn"]
    colors = {"round_robin": "#4285F4", "least_conn": "#EA4335"}
    offsets = {"round_robin": -0.15, "least_conn": 0.15}
    for algo in algos:
        xs, ys = [], []
        for r in rates:
            g = df[(df["algorithm"] == algo) & (df["rate_target_rps"] == r)]
            xbase = rates.index(r)
            for _, row in g.iterrows():
                x = xbase + offsets[algo] + (random.Random(str(row["run_id"])).uniform(-0.03, 0.03))
                xs.append(x)
                ys.append(row["post_p95_ms"])
                ax.scatter([x], [row["post_p95_ms"]], color=colors[algo], alpha=0.6, s=30)
            means = g["post_p95_ms"].astype(float)
            if len(means):
                ax.scatter([xbase + offsets[algo]], [means.mean()], color=colors[algo], marker="D", s=60, label=f"{algo} mean" if r == rates[0] else "")
                ax.errorbar([xbase + offsets[algo]], [means.mean()], yerr=[means.std(ddof=1) if len(means)>1 else 0], color=colors[algo], capsize=4, fmt='none')
    ax.set_xticks(list(range(len(rates))))
    ax.set_xticklabels([f"{r} rps" for r in rates])
    ax.set_ylabel("POST p95 latency (ms)")
    ax.set_title("POST p95 by algorithm and rate (points=runs, diamond=mean±sd)")
    # de-dup legend
    handles, labels = ax.get_legend_handles_labels()
    uniq = dict(zip(labels, handles))
    ax.legend(uniq.values(), uniq.keys())
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(out_dir / "chart_p95_by_algo_rate.png", dpi=150)
    plt.close(fig)


def plot_distribution(df: pd.DataFrame, out_dir: Path) -> None:
    # grouped bars: for each rate, per algorithm show mean requests per replica (from distributions)
    # aggregate replica distributions
    fig, axes = plt.subplots(1, len(sorted(df["rate_target_rps"].unique())), figsize=(12, 5), squeeze=False)
    rates = sorted(df["rate_target_rps"].unique())
    for ax, rate in zip(axes[0], rates):
        sub = df[df["rate_target_rps"] == rate]
        algos = ["round_robin", "least_conn"]
        # collect replica names across both
        replica_names = set()
        for _, row in sub.iterrows():
            d = json.loads(row["replica_distribution"])
            replica_names.update(d.keys())
        replica_names = sorted(replica_names)
        if not replica_names:
            replica_names = ["none"]
        x = np.arange(len(replica_names))
        width = 0.35
        colors = {"round_robin": "#4285F4", "least_conn": "#EA4335"}
        for i, algo in enumerate(algos):
            vals = []
            for rn in replica_names:
                # mean across runs for this algo/rate
                run_vals = []
                for _, row in sub[sub["algorithm"] == algo].iterrows():
                    d = json.loads(row["replica_distribution"])
                    run_vals.append(d.get(rn, 0))
                vals.append(np.mean(run_vals) if run_vals else 0)
            ax.bar(x + (i - 0.5) * width, vals, width, label=algo, color=colors[algo], alpha=0.8)
        ax.set_xticks(x)
        ax.set_xticklabels([n[:8] for n in replica_names], rotation=30, ha="right", fontsize=7)
        ax.set_title(f"Rate {rate} rps")
        ax.set_ylabel("Mean requests per replica (per run)")
        ax.legend(fontsize=8)
        ax.grid(axis="y", alpha=0.3)
    fig.suptitle("Requests per replica by algorithm and rate (mean over runs)")
    fig.tight_layout()
    fig.savefig(out_dir / "chart_distribution_by_algo_rate.png", dpi=150)
    plt.close(fig)


def plot_ecdf(results_dir: Path, out_dir: Path, high_rate: float) -> None:
    # pooled POST latency per algorithm at HIGH rate (measured phase, ok)
    fig, ax = plt.subplots(figsize=(8, 5))
    for algo, color in [("round_robin", "#4285F4"), ("least_conn", "#EA4335")]:
        vals = []
        for p in sorted(results_dir.glob("*/summary.json")):
            d = json.loads(p.read_text())
            if d.get("mode") != "main" or d.get("algorithm") != algo or float(d.get("rate_target_rps")) != float(high_rate):
                continue
            raw = p.parent / "raw.csv"
            if not raw.exists():
                continue
            rdf = pd.read_csv(raw)
            m = rdf[(rdf["phase"] == "measure") & (rdf["task_status"] == "ok")]
            vals.extend(m["post_latency_ms"].dropna().astype(float).tolist())
        if not vals:
            continue
        xs = np.sort(np.array(vals))
        ys = np.arange(1, len(xs) + 1) / len(xs)
        ax.step(xs, ys, where="post", label=f"{algo} (n={len(xs)})", color=color)
    ax.set_xlabel("POST latency (ms)")
    ax.set_ylabel("ECDF")
    ax.set_title(f"ECDF of pooled POST latency at HIGH rate ({high_rate} rps)")
    ax.legend()
    ax.grid(alpha=0.3)
    fig.tight_layout()
    fig.savefig(out_dir / "chart_ecdf_post_high.png", dpi=150)
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results-dir", default="experiments/results/main")
    ap.add_argument("--out-dir", default="experiments/results/main")
    args = ap.parse_args()
    results_dir = Path(args.results_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    df = load_runs(results_dir)
    if df.empty:
        print("No main runs found")
        return
    df.to_csv(out_dir / "runs_main.csv", index=False)
    stats_df, tests_df = make_stats(df, out_dir)
    print("=== summary_main.csv ===")
    print(stats_df.to_string(index=False))
    print("\n=== stats_main.csv ===")
    print(tests_df.to_string(index=False))
    plot_p95(df, out_dir)
    plot_distribution(df, out_dir)
    high = float(df["rate_target_rps"].max())
    plot_ecdf(results_dir, out_dir, high)
    print("\nCharts:")
    for p in sorted(out_dir.glob("chart_*.png")):
        print(" -", p.name)


if __name__ == "__main__":
    main()
