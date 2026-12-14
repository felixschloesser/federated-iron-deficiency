"""What one training run may spend of a past patient's privacy (the report's
issue A: L4 and D1): the noise per record each hospital derives for a run, and
the rounds it refuses (ml/training.py)."""

import pandas as pd
import pytest

from analysis.noise import batches_of
from analysis.simulation import CONFIG
from ml.cohort import FEATURES, MIN_PAST_PATIENTS
from ml.training import OverBudget, budget, run_noise
from ml.training_cohort import RUN_BUDGET
from ml.validation import load_data

# The batches of the smallest training cohort a hospital may provide.
BATCHES = batches_of(MIN_PAST_PATIENTS)


def cohort_of(size: int) -> pd.DataFrame:
    return pd.DataFrame(
        {var: [float(row) for row in range(size)] for var in FEATURES}
        | {"iron_deficient": [row % 2 for row in range(size)]}
    )


def test_the_budget_counts_batches_as_the_training_does() -> None:
    """Pass: analysis/noise.py's batches of a cohort are those the training
    draws, so what it prints of a cohort's noise is what the hospital trains
    with."""
    for size in (MIN_PAST_PATIENTS, 855, 4283):
        assert batches_of(size) == len(
            load_data(cohort_of(size), CONFIG["batch-size"]).train
        )


@pytest.mark.parametrize(
    ("batches", "epochs", "rounds"),
    [(BATCHES, 10, 3), (BATCHES, 1, 30), (1, 1, 3), (BATCHES, 1, 3)],
)
def test_whatever_the_run_configuration_a_run_spends_its_budget_and_no_more(
    batches: int, epochs: int, rounds: int
) -> None:
    """The startup writes the run configuration. Pass: for ten local epochs,
    thirty rounds, one batch holding the whole split and the default run, the
    hospital's noise keeps the run's epsilon at most RUN_BUDGET and within 0.01
    of it."""
    noise = run_noise(batches=batches, epochs=epochs, rounds=rounds, trained=0)
    assert RUN_BUDGET - 0.01 <= budget(noise, batches, rounds * epochs * batches)
    assert budget(noise, batches, rounds * epochs * batches) <= RUN_BUDGET


def test_the_default_runs_last_round_is_its_last() -> None:
    """Pass: the hospital's side trains every stated round of the default run on
    the smallest cohort, and refuses one more."""
    rounds = CONFIG["num-server-rounds"]
    for trained in range(rounds):
        run_noise(
            batches=BATCHES,
            epochs=CONFIG["local-epochs"],
            rounds=rounds,
            trained=trained,
        )
    with pytest.raises(OverBudget, match="has trained"):
        run_noise(
            batches=BATCHES,
            epochs=CONFIG["local-epochs"],
            rounds=rounds,
            trained=rounds,
        )
