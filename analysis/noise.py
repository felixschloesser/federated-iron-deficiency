"""What the noise per record buys and costs, at several noise levels: why
ml/training.py trains with 0.5.

Per level: how often the startup finds a planted record (analysis/planted.py;
0.5 is guessing, standard error about 0.03); the federated model's AUROC over the hospitals' validation
splits; each hospital's gain in test AUROC over training alone without noise
(what tests/ml/test_federation_pays.py asserts); and the privacy budget epsilon
one run at the default configuration spends per hospital, at delta 1e-5, from
Opacus's accountant. Epsilon adds up over runs.

"none" trains as before the fix; 0.0 clips each record's gradient and adds no
noise. The run takes about ten minutes."""

import numpy as np
import pandas as pd
import torch
from opacus.accountants import RDPAccountant
from sklearn.metrics import roc_auc_score

from analysis.planted import detected
from analysis.simulation import CONFIG, alone, federated
from ml import training
from ml.dataset import cohorts
from ml.validation import evaluate, load_data

LEVELS = (None, 0.0, 0.5, 0.7, 1.0, 2.0, 4.0)
DELTA = 1e-5
# 200 runs a side: at the test's 20 the levels cannot be told apart.
PLANTED_SEEDS = range(200)
SEEDS = range(5)


def epsilon(noise: float, cohort: pd.DataFrame) -> float:
    """The budget one default run spends on a hospital's training split. Opacus
    draws each record into a batch with probability one over the number of
    batches, once per batch, epoch and round."""
    batches = len(load_data(cohort, CONFIG["batch-size"]).train)
    accountant = RDPAccountant()
    for _ in range(CONFIG["num-server-rounds"] * CONFIG["local-epochs"] * batches):
        accountant.step(noise_multiplier=noise, sample_rate=1 / batches)
    return accountant.get_epsilon(DELTA)


def main() -> None:
    all_cohorts = cohorts()
    validations = [load_data(cohort).validation for cohort in all_cohorts]
    tests = [load_data(cohort).test for cohort in all_cohorts]
    alone_aurocs = np.array(
        [
            [
                evaluate(alone(cohort, seed), test).auroc
                for cohort, test in zip(all_cohorts, tests, strict=True)
            ]
            for seed in SEEDS
        ]
    )
    configured = training.NOISE_MULTIPLIER
    print(
        f"{'noise':<6} | planted record found | validation AUROC"
        " | gain over alone (large, medium, small) | epsilon (large, medium, small)"
    )
    try:
        for level in LEVELS:
            if level is not None:
                training.NOISE_MULTIPLIER = level
            found = detected(all_cohorts, PLANTED_SEEDS, noisy=level is not None)
            pooled, gains = [], []
            for seed in SEEDS:
                randomness = (
                    None if level is None else torch.Generator().manual_seed(seed)
                )
                model = federated(all_cohorts, seed, randomness)
                results = [evaluate(model, validation) for validation in validations]
                pooled.append(
                    roc_auc_score(
                        np.concatenate([result.labels for result in results]),
                        np.concatenate([result.probabilities for result in results]),
                    )
                )
                gains.append([evaluate(model, test).auroc for test in tests])
            gain = (np.array(gains) - alone_aurocs).mean(axis=0)
            budget = (
                "none"
                if not level
                else ", ".join(
                    f"{epsilon(level, cohort):.1f}" for cohort in all_cohorts
                )
            )
            print(
                f"{'none' if level is None else level:<6} | {found:>20.3f}"
                f" | {np.mean(pooled):.3f} ± {np.std(pooled):.3f}"
                f"    | {', '.join(f'{value:+.3f}' for value in gain):<37} | {budget}"
            )
    finally:
        training.NOISE_MULTIPLIER = configured


if __name__ == "__main__":
    main()
