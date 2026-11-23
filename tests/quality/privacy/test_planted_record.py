"""Whether the startup can tell that one woman's record was in a hospital's
training cohort (the report's issue A: L4 and D1), measured on her worst case,
a planted record.

One artificial woman, iron deficient and with every value at the highest her
hospital's cohort holds, takes the place of an ordinary woman in the smallest
hospital's training split. Each seed trains the run once with her and once
without, as tests/ml/test_federation_pays.py trains it. The startup scores her
record as a loss-threshold attack does (Yeom et al. 2018): how much her loss
drops between the model it sent and the one it received, summed over the
rounds. It knows her values, her label and the hospital's standardization, more
than the startup has.

Measured on the pinned NHANES revision (2026-11-23), 20 seeds: from the
hospital's own update the startup ranks every run with her above every run
without (AUC 1.00); from the hospitals' average alone, AUC 0.67."""

import copy

import numpy as np
import pandas as pd
import pytest
import torch
from sklearn.metrics import roc_auc_score
from torch import nn

from ml.cohort import FEATURES
from ml.dataset import cohorts as cycle_cohorts
from ml.final_model import Net
from ml.training import dataset_size
from ml.validation import load_data, standardization
from tests.ml.test_federation_pays import CONFIG, averaged, trained
from tests.quality.privacy.test_updates import names_in

SEEDS = range(20)
# The share of pairs, a run with her and a run without, that the startup may
# put in the right order: 0.5 is guessing, 1.0 is telling every time.
DETECTED_AT_MOST = 0.8


def standardized(values: pd.Series, cohort: pd.DataFrame) -> torch.Tensor:
    """One woman's values as the model reads them at the cohort's hospital."""
    mean, std = standardization(cohort)
    return torch.tensor(((values - mean) / std).to_numpy(dtype=np.float32))


def with_planted(cohort: pd.DataFrame, values: pd.Series) -> pd.DataFrame:
    """The cohort with the planted woman in the place of the first iron-deficient
    woman whose place is trained on. The split keeps its rows, as it depends on
    the labels only; and not every place is trained on, as the loader drops the
    same last, smaller batch every round."""
    for place in cohort.index[cohort["iron_deficient"] == 1]:
        planted = cohort.copy()
        planted.loc[place, FEATURES] = values.to_numpy()
        row = standardized(values, planted)
        batches = load_data(planted, CONFIG["batch-size"]).train
        if any(torch.isclose(batch, row).all(dim=1).any() for batch, _ in batches):
            return planted
    raise ValueError("No iron-deficient woman's place is trained on.")


@torch.no_grad()
def loss_drop(
    sent: Net, received: Net, features: torch.Tensor, label: torch.Tensor
) -> float:
    """How much better the received model fits one record than the model sent."""
    criterion = nn.BCEWithLogitsLoss()
    sent.eval()
    received.eval()
    return float(
        criterion(sent(features), label) - criterion(received(features), label)
    )


def suspicion(
    cohorts: list[pd.DataFrame],
    hospital: int,
    seed: int,
    features: torch.Tensor,
    label: torch.Tensor,
    *,
    masked: bool,
) -> float:
    """The startup's score that the record was trained on at `hospital`: its
    loss drop summed over a run's rounds, in that hospital's own update, or in
    the hospitals' average if the updates are masked."""
    torch.manual_seed(seed)
    model = Net()
    examples = [dataset_size(load_data(cohort).train) for cohort in cohorts]
    total = 0.0
    for _ in range(CONFIG["num-server-rounds"]):
        updates = [trained(copy.deepcopy(model), cohort, seed) for cohort in cohorts]
        average = averaged(updates, examples)
        received = Net()
        received.load_state_dict(average if masked else updates[hospital])
        total += loss_drop(model, received, features, label)
        model = Net()
        model.load_state_dict(average)
    return total


# Once the issue is fixed and this mark comes off, mark the test `nhanes`: it
# trains on the pinned NHANES revision, 40 runs.
@pytest.mark.privacy_issue
def test_the_startup_cannot_tell_a_planted_record_was_trained_on() -> None:
    """Threats L4 and D1 (issue A). Pass: over 20 seeds, the startup puts a run
    with the planted woman above a run without her in at most 4 of 5 pairs (AUC
    0.8), from what the code lets it receive: each hospital's own update, or
    only the hospitals' average once both apps use SecAgg+. Which of the two is
    read from the source, as test_updates.py reads it; the runs are simulated
    without Flower."""
    cohorts = cycle_cohorts()
    smallest = min(range(len(cohorts)), key=lambda at: len(cohorts[at]))
    ordinary = cohorts[smallest]
    values = ordinary[FEATURES].max()
    worlds = {True: with_planted(ordinary, values), False: ordinary}
    features = standardized(values, ordinary).unsqueeze(0)
    label = torch.ones(1)
    masked = "secaggplus_mod" in names_in(
        "client_app.py"
    ) and "SecAggPlusWorkflow" in names_in("server_app.py")

    trained_on, scores = [], []
    for planted, cohort in worlds.items():
        for seed in SEEDS:
            run = [*cohorts[:smallest], cohort, *cohorts[smallest + 1 :]]
            trained_on.append(planted)
            scores.append(
                suspicion(run, smallest, seed, features, label, masked=masked)
            )
    detected = float(roc_auc_score(trained_on, scores))
    assert detected <= DETECTED_AT_MOST, detected
