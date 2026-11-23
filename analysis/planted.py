"""A planted record: the worst case of membership inference (the report's issue
A: L4 and D1), and what tests/quality/privacy/test_planted_record.py asserts.

One artificial woman, iron deficient and with every value at the highest her
hospital's cohort holds, takes the place of an ordinary woman in the smallest
hospital's training split. Each seed trains the run once with her and once
without. The startup scores her record as a loss-threshold attack does (Yeom et
al. 2018): how much her loss drops between the model it sent and the one it
received, summed over the rounds. It knows her values, her label and the
hospital's standardization, more than the startup has.

Run as a module, it prints the share of pairs, a run with her and a run without,
that the startup puts in the right order (AUC), without the noise per record
and with it."""

from collections.abc import Iterable

import numpy as np
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score
from torch import nn

from analysis.simulation import CONFIG, rounds
from ml.cohort import FEATURES
from ml.dataset import cohorts as cycle_cohorts
from ml.final_model import Net
from ml.validation import load_data, standardization


def standardized(values: pd.Series, cohort: pd.DataFrame) -> torch.Tensor:
    """One woman's values as the model reads them at the cohort's hospital."""
    mean, std = standardization(cohort)
    return torch.tensor(((values - mean) / std).to_numpy(dtype=np.float32))


def with_planted(cohort: pd.DataFrame, values: pd.Series) -> pd.DataFrame:
    """The cohort with the planted woman in the place of the first iron-deficient
    woman whose place is trained on. The split keeps its rows, as it depends on
    the labels only; and without the noise not every place is trained on, as the
    loader then drops the same last, smaller batch every round."""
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


def detected(
    cohorts: list[pd.DataFrame], seeds: Iterable[int], *, noisy: bool
) -> float:
    """The share of pairs, a run with the planted woman and a run without her,
    that the startup puts in the right order from the smallest hospital's own
    update: 0.5 is guessing, 1.0 is telling every time."""
    smallest = min(range(len(cohorts)), key=lambda at: len(cohorts[at]))
    ordinary = cohorts[smallest]
    values = ordinary[FEATURES].max()
    worlds = {True: with_planted(ordinary, values), False: ordinary}
    features = standardized(values, ordinary).unsqueeze(0)
    label = torch.ones(1)

    trained_on, scores = [], []
    for planted, cohort in worlds.items():
        for seed in seeds:
            run = [*cohorts[:smallest], cohort, *cohorts[smallest + 1 :]]
            # Each run draws its own batches and noise, with her or without.
            randomness = (
                torch.Generator().manual_seed(2 * seed + planted) if noisy else None
            )
            trained_on.append(planted)
            scores.append(
                sum(
                    loss_drop(sent, updates[smallest], features, label)
                    for sent, updates, _ in rounds(run, seed, randomness)
                )
            )
    return float(roc_auc_score(trained_on, scores))


if __name__ == "__main__":
    for name, noisy in (("without noise", False), ("with noise", True)):
        for seeds in (range(20), range(200)):
            found = detected(cycle_cohorts(), seeds, noisy=noisy)
            print(f"{name}, {len(seeds)} runs a side: AUC {found:.3f}")
