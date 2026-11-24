"""What the noise per record buys, and what it asks of a cohort: why
ml/training.py trains with 1.0 and a training cohort needs
ml.cohort.MIN_PAST_PATIENTS.

Per noise level, with the hospitals that have enough past patients training
together: how often the startup finds a planted record (analysis/planted.py;
0.5 is guessing, standard error about 0.03); the model's AUROC over every
hospital's validation split; and the privacy budget epsilon one run at the
default configuration spends on each training hospital, at delta 1e-5, from
Opacus's accountant. What the noise costs each hospital against training alone
is analysis/alone.py's.

Then, at the product's noise, the budget by cohort size, and the smallest
cohort whose budget stays below ln 1000. A budget of epsilon lets an attacker's
odds that a woman is in the cohort grow e^epsilon-fold at most; at ln 1000 a
test that wrongly flags 1 woman in 1,000 may catch every member, so beyond it
the guarantee no longer limits the attacker Carlini et al. (2022) measure by.
The 1 in 1,000 is a choice: 1 in 100 would ask for a budget below 4.6.

Epsilon is per run and adds up over runs. "none" trains as before the fix; 0.0
clips each record's gradient and adds no noise. About ten minutes."""

import functools
import math

import numpy as np
import torch
from opacus.accountants import RDPAccountant
from sklearn.metrics import roc_auc_score

from analysis.planted import DELTA, detected
from analysis.simulation import CONFIG, rounds, training
from ml import training as product
from ml.cohort import MIN_PAST_PATIENTS
from ml.dataset import CYCLES, cohorts
from ml.validation import evaluate, load_data

LEVELS = (None, 0.0, 0.5, 1.0, 2.0, 4.0)
# 200 runs a side: at 20 the levels cannot be told apart.
PLANTED_SEEDS = range(200)
SEEDS = range(5)
# Beyond this budget the guarantee no longer limits an attacker who wrongly
# flags 1 woman in 1,000.
BUDGET_BELOW = math.log(1000)


def batches_of(cohort_size: int) -> int:
    """The batches an epoch draws from a cohort's training split, which is what
    is left after a fifth goes to the test split and a fifth of the rest to the
    validation split (ml.validation), each rounded up."""
    kept = cohort_size - math.ceil(0.2 * cohort_size)
    return int((kept - math.ceil(0.2 * kept)) // CONFIG["batch-size"])


@functools.cache
def budget_of(noise: float, batches: int) -> float:
    accountant = RDPAccountant()
    for _ in range(CONFIG["num-server-rounds"] * CONFIG["local-epochs"] * batches):
        accountant.step(noise_multiplier=noise, sample_rate=1 / batches)
    return accountant.get_epsilon(DELTA)


def budget(noise: float, cohort_size: int) -> float:
    """The epsilon one default run spends on a cohort of that many past
    patients. Opacus draws each record into a batch with probability one over
    the number of batches, once per batch, epoch and round."""
    return budget_of(noise, batches_of(cohort_size))


def smallest_cohort(noise: float) -> int:
    """The fewest past patients whose budget for one run stays below
    BUDGET_BELOW."""
    size = int(CONFIG["batch-size"])
    while batches_of(size) < 1 or budget(noise, size) >= BUDGET_BELOW:
        size += 1
    return size


def main() -> None:
    all_cohorts = cohorts()
    trainers = [all_cohorts[at] for at in training(all_cohorts)]
    names = [list(CYCLES)[at] for at in training(all_cohorts)]
    validations = [load_data(cohort).validation for cohort in all_cohorts]
    configured = product.NOISE_MULTIPLIER
    print(f"trained by {', '.join(names)}")
    print(
        f"{'noise':<6} | planted record found | validation AUROC"
        f" | epsilon ({', '.join(names)})"
    )
    try:
        for level in LEVELS:
            if level is not None:
                product.NOISE_MULTIPLIER = level
            found = detected(PLANTED_SEEDS, noisy=level is not None)
            pooled = []
            for seed in SEEDS:
                randomness = (
                    None if level is None else torch.Generator().manual_seed(seed)
                )
                *_, last = rounds(trainers, seed, randomness)
                results = [evaluate(last.average, part) for part in validations]
                pooled.append(
                    roc_auc_score(
                        np.concatenate([result.labels for result in results]),
                        np.concatenate([result.probabilities for result in results]),
                    )
                )
            spent = (
                "none"
                if not level
                else ", ".join(
                    f"{budget(level, len(cohort)):.1f}" for cohort in trainers
                )
            )
            print(
                f"{'none' if level is None else level:<6} | {found:>20.3f}"
                f" | {np.mean(pooled):.3f} ± {np.std(pooled):.3f}    | {spent}"
            )
    finally:
        product.NOISE_MULTIPLIER = configured

    print(f"\nbudget of one run at noise {configured}, by past patients in the cohort:")
    for size in (310, 400, 500, 712, 1000, 1267, 2000, 5000):
        print(f"  {size:>5}: {budget(configured, size):.1f}")
    print(
        f"smallest cohort with a budget below ln 1000 = {BUDGET_BELOW:.1f}:"
        f" {smallest_cohort(configured)} (ml.cohort.MIN_PAST_PATIENTS is"
        f" {MIN_PAST_PATIENTS})"
    )


if __name__ == "__main__":
    main()
