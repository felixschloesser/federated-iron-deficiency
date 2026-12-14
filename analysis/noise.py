"""What the noise per record buys, and what it costs: the noise each hospital
derives so that one run spends half its promise (ml/training.py, run_noise).

Per hospital that trains: its past patients, the noise it derives for a run at
the default configuration, and the epsilon that run spends, at delta 1e-5, from
Opacus's accountant. Then, with those hospitals training together, without the
noise and with it: how often the startup finds a planted record
(analysis/planted.py; 0.5 is guessing, standard error about 0.03), and the
model's AUROC over every hospital's validation split. What the noise costs each
hospital against training alone is analysis/alone.py's. Last, the noise by
cohort size: the smaller the cohort, the more noise the same budget takes.

Measured on the pinned NHANES revision (2026-12-14): the large, medium and
small hospital (4,283, 855 and 620 past patients) derive a noise of 1.36, 2.61
and 2.97, each run spending an epsilon of 1.146 to 1.149 of the 1.151 allowed.
The planted record is found in 0.487 of pairs with the noise (1.000 without),
and the validation AUROC is 0.800 ± 0.004 (0.804 ± 0.001 without). At the fixed
noise of 1.0 before, a run spent 2.2, 5.4 and 6.2, the planted record was found
in 0.527 of pairs, and the AUROC was 0.802 ± 0.003. About two minutes."""

import math

import numpy as np
import torch
from sklearn.metrics import roc_auc_score

from analysis.planted import detected
from analysis.simulation import CONFIG, rounds, training
from ml import training as product
from ml.dataset import CYCLES, cohorts
from ml.validation import evaluate, load_data

# 200 runs a side: at 20 the difference cannot be told apart.
PLANTED_SEEDS = range(200)
SEEDS = range(5)


def batches_of(cohort_size: int) -> int:
    """The batches an epoch draws from a cohort's training split, which is what
    is left after a fifth goes to the test split and a fifth of the rest to the
    validation split (ml.validation), each rounded up."""
    kept = cohort_size - math.ceil(0.2 * cohort_size)
    return int((kept - math.ceil(0.2 * kept)) // CONFIG["batch-size"])


def noise_and_budget(cohort_size: int) -> tuple[float, float]:
    """The noise a hospital of that many past patients derives for one default
    run, and the epsilon the run spends at it (ml.training.run_noise)."""
    batches = batches_of(cohort_size)
    steps = CONFIG["num-server-rounds"] * CONFIG["local-epochs"] * batches
    noise = product.noise_for(batches, steps)
    return noise, product.budget(noise, batches, steps)


def main() -> None:
    all_cohorts = cohorts()
    trainers = [all_cohorts[at] for at in training(all_cohorts)]
    names = [list(CYCLES)[at] for at in training(all_cohorts)]
    validations = [load_data(cohort).validation for cohort in all_cohorts]
    print("hospital   | past patients | noise | epsilon of one run")
    for name, cohort in zip(names, trainers, strict=True):
        noise, spent = noise_and_budget(len(cohort))
        print(f"{name:<10} | {len(cohort):>13} | {noise:.2f}  | {spent:.3f}")
    print(f"\ntrained by {', '.join(names)}")
    print("noise   | planted record found | validation AUROC")
    for noisy in (False, True):
        found = detected(PLANTED_SEEDS, protection="noise" if noisy else "none")
        pooled = []
        for seed in SEEDS:
            randomness = torch.Generator().manual_seed(seed) if noisy else None
            *_, last = rounds(trainers, seed, randomness)
            results = [evaluate(last.average, part) for part in validations]
            pooled.append(
                roc_auc_score(
                    np.concatenate([result.labels for result in results]),
                    np.concatenate([result.probabilities for result in results]),
                )
            )
        print(
            f"{'derived' if noisy else 'none':<7} | {found:>20.3f}"
            f" | {np.mean(pooled):.3f} ± {np.std(pooled):.3f}"
        )

    print("\nnoise of one default run, by past patients in the cohort:")
    for size in (500, 620, 855, 1000, 2000, 4283, 5000):
        print(f"  {size:>5}: {noise_and_budget(size)[0]:.2f}")


if __name__ == "__main__":
    main()
