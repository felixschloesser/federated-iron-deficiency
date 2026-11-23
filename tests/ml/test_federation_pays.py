"""The report's claim, measured: no hospital loses by federating, and the
smallest gains.

Each hospital's test AUROC of the federated model, against the same network
trained on that hospital's cohort alone with the same run configuration,
averaged over five seeds, as one seed's draw moves the smallest hospital's
gain by about ±0.02. The training is the ClientApp's: the cohort loaded
afresh each round (ml.validation.load_data), ml.training.train with its noise
per record, dropout seeded as ml.client_app and ml.server_app seed it; the
aggregation FedAvg's: weights averaged by each hospital's training examples
(analysis/simulation.py).
A hospital alone trains without the noise, as it sends its weights to no one:
the question is whether joining, with the protection joining needs, still pays.

What it guards: a change to the cohort, the label or the noise (ml/, the
hospital's lab records) that takes away the benefit. What it does not: the
aggregation, which production leaves to Flower's FedAvg, nor the run
configuration.

Measured on the pinned NHANES revision (2026-11-23), seeds 0–4: +0.023, +0.009
and +0.029; seeds 5–14: +0.021, +0.003 and +0.022. Without the noise
(2026-11-07), seeds 0–4: +0.016, +0.004 and +0.062: the protection costs the
smallest hospital about half of what it gains."""

import pandas as pd
import pytest
import torch

from analysis.simulation import CONFIG, federated, trained
from ml.dataset import cohorts as cycle_cohorts
from ml.final_model import Net
from ml.training import dataset_size
from ml.validation import evaluate, load_data

pytestmark = pytest.mark.nhanes

# How much worse than alone a hospital may do on average, and how much better
# the smallest must: an AUROC on a test split of 19–84 iron-deficient women
# resolves differences of a few hundredths at best. 0.02 is what the smallest
# keeps of its gain once every hospital trains with noise; it was 0.03 before.
NO_WORSE_BY = 0.01
SMALLEST_GAINS = 0.02
SEEDS = range(5)


def alone(cohort: pd.DataFrame, seed: int) -> Net:
    """The same network, configuration and seeds, on one hospital's cohort,
    without the noise."""
    torch.manual_seed(seed)
    model = Net()
    for _ in range(CONFIG["num-server-rounds"]):
        trained(model, cohort, seed, None)
    return model


def test_no_hospital_loses_by_federating_and_the_smallest_gains() -> None:
    cohorts = cycle_cohorts()
    tests = [load_data(cohort).test for cohort in cohorts]
    gains = [0.0] * len(cohorts)
    for seed in SEEDS:
        model = federated(cohorts, seed, torch.Generator().manual_seed(seed))
        for at, (cohort, test) in enumerate(zip(cohorts, tests, strict=True)):
            gains[at] += (
                evaluate(model, test).auroc - evaluate(alone(cohort, seed), test).auroc
            ) / len(SEEDS)
    assert min(gains) >= -NO_WORSE_BY, gains
    smallest = min(range(len(tests)), key=lambda at: dataset_size(tests[at]))
    assert gains[smallest] >= SMALLEST_GAINS, gains
