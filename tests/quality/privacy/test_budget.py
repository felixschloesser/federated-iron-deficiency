"""What one training run may spend of a past patient's privacy (the report's
issue A: L4 and D1): the budget epsilon of the noise per record, at the
smallest cohort a hospital may provide (analysis/noise.py)."""

import pandas as pd

from analysis.noise import BUDGET_BELOW, batches_of, budget
from analysis.simulation import CONFIG
from ml.cohort import FEATURES, MIN_PAST_PATIENTS
from ml.training import NOISE_MULTIPLIER
from ml.validation import load_data


def cohort_of(size: int) -> pd.DataFrame:
    return pd.DataFrame(
        {var: [float(row) for row in range(size)] for var in FEATURES}
        | {"iron_deficient": [row % 2 for row in range(size)]}
    )


def test_the_smallest_training_cohort_keeps_within_the_budget() -> None:
    """Pass: one run at the default configuration spends an epsilon below ln
    1000 on a cohort of ml.cohort.MIN_PAST_PATIENTS, and would spend more than
    that on a cohort one past patient smaller. So a change to the noise, to the
    run configuration or to the minimum that takes the three apart fails here."""
    for size in (MIN_PAST_PATIENTS - 1, MIN_PAST_PATIENTS):
        # The budget counts batches as the training does.
        assert batches_of(size) == len(
            load_data(cohort_of(size), CONFIG["batch-size"]).train
        )
    assert budget(NOISE_MULTIPLIER, MIN_PAST_PATIENTS) < BUDGET_BELOW
    assert budget(NOISE_MULTIPLIER, MIN_PAST_PATIENTS - 1) >= BUDGET_BELOW
