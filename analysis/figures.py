"""The data behind the report's figures, written as JSON beside its Typst source:
the accuracy cost of the privacy budget (analysis/epsilon.py), the learning
curve with each part of record-level DP (analysis/learning_curve.py), and the
startup's score with and without each canary (analysis/planted.py).

Run: uv run --frozen python -m analysis.figures report/fig (about ten minutes on
eight cores)."""

import json
import os
import sys
from datetime import date
from multiprocessing import Pool
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.metrics import roc_auc_score

from analysis import epsilon, learning_curve, planted
from analysis.simulation import Protection

PROTECTIONS: tuple[Protection, ...] = ("shuffled", "sampled", "clipped", "noise")
# The audit's canaries, as the report's histograms name them: highest values in
# the cohort, its median values, and ten times as far out as any real record.
CANARIES = {"": 0, "median-": planted.AVERAGE, "far-": 6}
AUDIT_RUNS = 200
BINS = 24


def sweep(pool: Any) -> dict[str, Any]:
    """The pooled validation AUROC at each lifetime budget, and without noise."""
    rows: dict[str, Any] = {"epsilon": [], "auroc": [], "sd": [], "noise": []}
    no_noise = pool.map(epsilon.pooled_auroc, [(None, seed) for seed in epsilon.SEEDS])
    for lifetime in epsilon.LIFETIME_BUDGETS:
        aurocs = pool.map(
            epsilon.pooled_auroc, [(lifetime, seed) for seed in epsilon.SEEDS]
        )
        rows["epsilon"].append(round(lifetime, 3))
        rows["auroc"].append(round(float(np.mean(aurocs)), 4))
        rows["sd"].append(round(float(np.std(aurocs)), 4))
        rows["noise"].append([round(value, 2) for value in epsilon.noises(lifetime)])
    return {
        "source": f"analysis/epsilon.py ({date.today()}), {len(epsilon.SEEDS)}"
        " seeds, pooled validation AUROC",
        "no_noise": {
            "auroc": round(float(np.mean(no_noise)), 4),
            "sd": round(float(np.std(no_noise)), 4),
        },
        **rows,
    }


def curve(protection: Protection) -> dict[str, list[float]]:
    """Each round's public AUROC with one protection: mean, lowest and highest."""
    aurocs = np.array(
        [learning_curve.curve(protection, seed) for seed in learning_curve.SEEDS]
    )
    return {
        "mean": [round(float(value), 4) for value in aurocs.mean(0)],
        "lo": [round(float(value), 4) for value in aurocs.min(0)],
        "hi": [round(float(value), 4) for value in aurocs.max(0)],
    }


def scores(pool: Any, at: int, protection: Protection) -> dict[str, Any]:
    """The startup's score (the canary's loss drop) for each run with her and
    without, binned, and the share of pairs it orders correctly."""
    drops = {
        with_her: np.array(
            [
                run[0][0]
                for run in pool.map(
                    planted.observed,
                    [(at, with_her, seed, protection) for seed in range(AUDIT_RUNS)],
                    chunksize=25,
                )
            ]
        )
        for with_her in (True, False)
    }
    edges = np.linspace(
        min(drops[True].min(), drops[False].min()),
        max(drops[True].max(), drops[False].max()),
        BINS + 1,
    )
    auc = roc_auc_score(
        [True] * AUDIT_RUNS + [False] * AUDIT_RUNS,
        np.concatenate([drops[True], drops[False]]),
    )
    return {
        "centers": [round(float(value), 6) for value in (edges[:-1] + edges[1:]) / 2],
        "width": round(float(edges[1] - edges[0]), 6),
        "with": np.histogram(drops[True], edges)[0].tolist(),
        "without": np.histogram(drops[False], edges)[0].tolist(),
        "auc": round(float(auc), 3),
    }


def main() -> None:
    out = Path(sys.argv[1])
    workers = min(8, os.cpu_count() or 1)
    with Pool(workers) as pool:
        histograms = {
            f"{prefix}{'dp' if protection == 'noise' else protection}": scores(
                pool, at, protection
            )
            for prefix, at in CANARIES.items()
            for protection in PROTECTIONS
        }
        (out / "canary-histograms.json").write_text(json.dumps(histograms))
        print("canary AUCs:", {key: value["auc"] for key, value in histograms.items()})
        curves = dict(zip(PROTECTIONS, pool.map(curve, PROTECTIONS), strict=True))
        (out / "learning-curve.json").write_text(json.dumps(curves))
        print(
            "learning curve means:",
            {name: values["mean"] for name, values in curves.items()},
        )
        swept = sweep(pool)
        (out / "epsilon-sweep.json").write_text(json.dumps(swept))
        print("sweep:", swept["no_noise"], list(zip(swept["epsilon"], swept["auroc"])))


if __name__ == "__main__":
    main()
