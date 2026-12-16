"""What one training run may spend of a past patient's privacy (the report's
R1: DD2): the noise per record each hospital derives for a run, and
the rounds it refuses (ml/hospital/training.py)."""

import pandas as pd
import pytest

from analysis.noise import batches_of
from analysis.simulation import CONFIG
from ml.hospital.training import OverBudget, budget, run_noise
from ml.hospital.training_cohort import RUN_BUDGET
from ml.shared.cohort import FEATURES
from ml.shared.validation import load_data

# The batches of the smallest hospital's training cohort, AZ Diest's.
BATCHES = batches_of(620)


def cohort_of(size: int) -> pd.DataFrame:
    return pd.DataFrame(
        {var: [float(row) for row in range(size)] for var in FEATURES}
        | {"iron_deficient": [row % 2 for row in range(size)]}
    )


def test_the_expected_batches_are_within_one_of_those_the_training_draws() -> None:
    """Threat DD2 (R1). Pass: analysis/noise.py's batches for a cohort size are
    within one of those the training draws from a cohort of that size, so its
    table of noise by size is what a hospital of that size would derive, give or
    take one batch."""
    for size in (620, 855, 4283):
        drawn = len(load_data(cohort_of(size), CONFIG["batch-size"]).train)
        assert abs(batches_of(size) - drawn) <= 1


@pytest.mark.parametrize(
    ("batches", "epochs", "rounds"),
    [(BATCHES, 10, 3), (BATCHES, 1, 30), (1, 1, 3), (BATCHES, 1, 3)],
)
def test_whatever_the_run_configuration_a_run_spends_its_budget_and_no_more(
    batches: int, epochs: int, rounds: int
) -> None:
    """Threat DD2 (R1); the startup writes the run configuration. Pass: for ten local epochs,
    thirty rounds, one batch holding the whole split and the default run, the
    hospital's noise keeps the run's epsilon at most RUN_BUDGET and within 0.01
    of it."""
    noise = run_noise(batches=batches, epochs=epochs, rounds=rounds, trained=0)
    assert RUN_BUDGET - 0.01 <= budget(noise, batches, rounds * epochs * batches)
    assert budget(noise, batches, rounds * epochs * batches) <= RUN_BUDGET


def test_the_default_runs_last_round_is_its_last() -> None:
    """Threat DD2 (R1). Pass: the hospital's side trains every stated round of the default run on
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


def test_the_noise_depends_on_the_split_size_epochs_and_rounds_only() -> None:
    """The accounting takes the training split's size as public (each update
    states it). Pass: two cohorts of one size with different values and labels
    get the same noise, and a cohort of another size another."""

    def noise_of(rows: pd.DataFrame) -> float:
        batches = len(load_data(rows, CONFIG["batch-size"]).train)
        return run_noise(batches=batches, epochs=1, rounds=3, trained=0)

    other = cohort_of(855) * 3
    assert noise_of(cohort_of(855)) == noise_of(other)
    assert noise_of(cohort_of(855)) != noise_of(cohort_of(4283))
