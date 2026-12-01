"""What one training run may spend of a past patient's privacy (the report's
issue A: L4 and D1): the budget epsilon of the noise per record, and the rule
the hospital's side refuses a run by (ml/training.py)."""

import pandas as pd
import pytest

from analysis.noise import batches_of, budget
from analysis.simulation import CONFIG
from ml.cohort import FEATURES, MIN_PAST_PATIENTS
from ml.training import BUDGET_BELOW, NOISE_MULTIPLIER, OverBudget, within_budget
from ml.validation import load_data

# The batches of the smallest training cohort a hospital may provide.
BATCHES = batches_of(MIN_PAST_PATIENTS)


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


def test_the_default_run_is_within_budget_and_its_last_round_is_its_last() -> None:
    """Pass: the hospital's side trains every stated round of the default run on
    the smallest cohort, and refuses one more."""
    rounds = CONFIG["num-server-rounds"]
    for trained in range(rounds):
        within_budget(
            batches=BATCHES,
            epochs=CONFIG["local-epochs"],
            rounds=rounds,
            trained=trained,
        )
    with pytest.raises(OverBudget, match="has trained"):
        within_budget(
            batches=BATCHES,
            epochs=CONFIG["local-epochs"],
            rounds=rounds,
            trained=rounds,
        )


@pytest.mark.parametrize(
    ("batches", "epochs", "rounds"),
    [(BATCHES, 10, 3), (BATCHES, 1, 30), (1, 1, 3), (BATCHES - 1, 1, 3)],
)
def test_a_run_that_would_spend_too_much_is_refused(
    batches: int, epochs: int, rounds: int
) -> None:
    """The startup writes the run configuration. Pass: the hospital's side
    refuses ten local epochs, thirty rounds, one batch holding the whole split,
    and a cohort one batch smaller, each of which would spend ln 1000 or more."""
    with pytest.raises(OverBudget, match="would spend an epsilon"):
        within_budget(batches=batches, epochs=epochs, rounds=rounds, trained=0)
