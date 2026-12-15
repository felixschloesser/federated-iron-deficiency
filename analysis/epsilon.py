"""What a stricter or looser privacy budget costs in accuracy: the federated
model's pooled validation AUROC at lifetime budgets from an epsilon of 0.25
to 20, against no noise. Below 0.25 Opacus's accountant fails at the noise it
would take.

The noise is found as ml.hospital.training.noise_for finds it, but over RDP orders up to
512: at the strict budgets the best order lies beyond Opacus's default 63, whose
bound would then ask for more noise than needed. At ln 10 the orders give the
same noise as the product's.

A record's lifetime budget is split over RUNS_PER_PATIENT runs, as the product
splits ln 10 (ml.hospital.training_cohort). For each budget, every hospital derives its
noise for one run as the product does (ml.hospital.training.noise_for); the run trains
with it, and the AUROC is pooled over the validation splits of every hospital.
Mean ± standard deviation over SEEDS.

Why: the product's ln 10 costs about 0.01 AUROC, because the task saturates
near 0.80 (analysis/central.py: logistic regression on the pooled records
reaches 0.804). This shows where the cost starts to grow.

Measured on the pinned NHANES revision (2026-12-14), each seed drawing its own
split, lifetime epsilon: AUROC (noise at the large, medium and small hospital):
no noise 0.809; 0.25: 0.763 (8, 18, 20); 0.5: 0.785 (4.25, 9.5, 11); 1: 0.797
(2.38, 5.12, 5.88); ln 10: 0.802 (1.37, 2.61, 2.97, the product); 5: 0.804; 10:
0.805; 20: 0.806. The cost is 0.007 at ln 10 and 0.012 at an epsilon of 1, and
grows below it.

Run: uv run --frozen python -m analysis.epsilon (a few minutes on eight cores)."""

import math
import os
from multiprocessing import Pool

import numpy as np
import torch
from opacus.accountants import RDPAccountant
from sklearn.metrics import roc_auc_score

import ml.hospital.training as product
from analysis import simulation
from analysis.simulation import CONFIG, rounds
from ml.hospital.training_cohort import RUNS_PER_PATIENT
from ml.shared.dataset import cohorts
from ml.shared.validation import evaluate, load_data

LIFETIME_BUDGETS = (0.25, 0.5, 1.0, math.log(10), 5.0, 10.0, 20.0)
SEEDS = range(10)
ORDERS = RDPAccountant.DEFAULT_ALPHAS + [float(order) for order in range(64, 513, 8)]
LIFETIME = math.log(10)


def budget(noise: float, batches: int, steps: int) -> float:
    """ml.hospital.training.budget, searching ORDERS."""
    accountant = RDPAccountant()
    for _ in range(steps):
        accountant.step(noise_multiplier=noise, sample_rate=1 / batches)
    return accountant.get_epsilon(product.DELTA, alphas=ORDERS)


def noise_for(batches: int, steps: int) -> float:
    """ml.hospital.training.noise_for at the lifetime budget this process spends."""
    run_budget = LIFETIME / RUNS_PER_PATIENT
    below, noise = 0.0, 1.0
    while budget(noise, batches, steps) > run_budget:
        below, noise = noise, 2 * noise
    while budget(noise, batches, steps) < run_budget - product.TOLERANCE:
        middle = (below + noise) / 2
        if budget(middle, batches, steps) > run_budget:
            below = middle
        else:
            noise = middle
    return noise


def run_noise(*, batches: int, epochs: int, rounds: int, trained: int) -> float:
    """ml.hospital.training.run_noise with noise_for over ORDERS, for the simulated runs."""
    return noise_for(batches, rounds * epochs * batches)


def spend(lifetime: float) -> None:
    """Make this process's simulated runs spend `lifetime` over RUNS_PER_PATIENT
    runs, with the noise found over ORDERS."""
    global LIFETIME
    LIFETIME = lifetime
    simulation.noise_of = run_noise


def pooled_auroc(run: tuple[float | None, int]) -> float:
    """The validation AUROC, pooled over every hospital, of one run at the given
    lifetime budget, or without the noise at None; the seed also draws the
    split, so the mean over seeds does not rest on one split."""
    lifetime, seed = run
    torch.set_num_threads(1)
    everyone = cohorts()
    trainers = everyone
    validations = [load_data(cohort, seed=seed).validation for cohort in everyone]
    if lifetime is None:
        randomness = None
    else:
        spend(lifetime)
        randomness = torch.Generator().manual_seed(seed)
    *_, last = rounds(trainers, seed, randomness, split=seed)
    results = [evaluate(last.average, part) for part in validations]
    return float(
        roc_auc_score(
            np.concatenate([result.labels for result in results]),
            np.concatenate([result.probabilities for result in results]),
        )
    )


def noises(lifetime: float) -> list[float]:
    """The noise each training hospital derives for one default run."""
    spend(lifetime)
    everyone = cohorts()
    return [
        noise_for(
            batches := len(load_data(cohort, CONFIG["batch-size"]).train),
            batches * CONFIG["local-epochs"] * CONFIG["num-server-rounds"],
        )
        for cohort in everyone
    ]


def main() -> None:
    print("lifetime epsilon | noise per hospital | pooled validation AUROC")
    budgets: list[float | None] = [None, *LIFETIME_BUDGETS]
    with Pool(min(8, os.cpu_count() or 1)) as pool:
        for lifetime in budgets:
            aurocs = pool.map(pooled_auroc, [(lifetime, seed) for seed in SEEDS])
            label = "no noise" if lifetime is None else f"{lifetime:.2f}"
            noise = (
                "-"
                if lifetime is None
                else ", ".join(f"{value:.2f}" for value in noises(lifetime))
            )
            print(
                f"{label:>16} | {noise:<18} | {np.mean(aurocs):.3f}"
                f" ± {np.std(aurocs):.3f}",
                flush=True,
            )


if __name__ == "__main__":
    main()
