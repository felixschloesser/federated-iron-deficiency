"""A planted record: an audit of what one hospital's update tells the startup
about one woman (the report's issue A: L4 and D1), and what
tests/quality/privacy/test_planted_record.py asserts.

The design is the privacy audit's (Jagielski et al. 2020): one artificial
record, a canary, takes the place of an ordinary woman in the training split
of the smallest hospital that trains, the run is trained many times with her and many
times without, and an attacker in the startup's place computes a statistic of
her record from each run. The two worlds differ by replacing one record, as
theirs do.

Canaries: every value at the highest, or at the lowest, her hospital's cohort
holds; and the direction in which the cohort varies least, scaled to the
largest row (Jagielski et al.'s ClipBKD). Each with either label.

Statistics, of each round's model sent and update received:
- loss drop: how much her loss drops from the model sent to the update, summed
  over the rounds;
- loss: minus her loss under the last update, the loss attack that Carlini et
  al. (2022) attribute to Yeom et al. (2018);
- gradient: the inner product of her clipped gradient at the model sent with
  the step the update took, summed over the rounds, as white-box audits score
  (Nasr et al. 2023).
The attacker knows her values, her label and the hospital's standardization,
more than the startup has.

Reported per canary and statistic, with the noise per record of ml/training.py:
the share of pairs, a run with her and a run without, put in the right order
(AUC; 0.5 is guessing); the share of runs with her above the statistic that 1
in 100 runs without her exceeds, which Carlini et al. ask for in place of an
average; and a lower bound on epsilon, at 95% confidence (Nasr et al. 2023, Eq.
9, with Clopper-Pearson bounds). The bound's threshold is chosen on the first
half of the runs and the bound computed on the second (Jagielski et al., Sec.
3). An epsilon for adding or removing a record allows up to twice as much for
replacing one, which is what is measured.

Measured on the pinned NHANES revision (2026-11-24), at the smallest hospital
that trains (712 past patients): the strongest pair, the highest values labelled
iron deficient with the gradient statistic, reaches AUC 0.553, and no pair
certifies an epsilon above 0, where one run may spend 5.8. The audit trains the
honest model: a model the startup built to single a record out is not tried,
and could come much closer to what that epsilon allows.

1,000 runs a side: about eleven minutes on eight cores."""

import functools
import math
import os
from collections.abc import Iterable
from multiprocessing import Pool
from typing import NamedTuple

import numpy as np
import numpy.typing as npt
import pandas as pd
import torch
from scipy.stats import beta
from sklearn.metrics import roc_auc_score
from torch import nn

from analysis.simulation import CONFIG, rounds, training
from ml.cohort import FEATURES
from ml.dataset import cohorts as cycle_cohorts
from ml.final_model import Net
from ml.training import MAX_GRADIENT_NORM
from ml.validation import load_data, standardization

STATISTICS = ("loss drop", "loss", "gradient")
# The delta of every epsilon in this folder.
DELTA = 1e-5
RUNS = 1000
CONFIDENCE = 0.95

Numbers = npt.NDArray[np.float64]


class Canary(NamedTuple):
    """A planted record: its name, its values and its label."""

    name: str
    values: pd.Series
    iron_deficient: int


def least_varying(cohort: pd.DataFrame) -> pd.Series:
    """The direction in which the cohort's standardized rows vary least, scaled
    to the largest row's norm, as values a lab record would hold."""
    mean, std = cohort[FEATURES].mean(), cohort[FEATURES].std()
    rows = ((cohort[FEATURES] - mean) / std).to_numpy(dtype=np.float64)
    direction = np.linalg.svd(rows, full_matrices=False).Vh[-1]
    scaled = direction * np.linalg.norm(rows, axis=1).max()
    return pd.Series(scaled, index=FEATURES) * std + mean


def canaries(cohort: pd.DataFrame) -> list[Canary]:
    """The planted records tried; the first is the one the test plants."""
    shapes = {
        "highest values": cohort[FEATURES].max(),
        "lowest values": cohort[FEATURES].min(),
        "least-varying direction": least_varying(cohort),
    }
    return [
        Canary(
            f"{name}, {'iron deficient' if label else 'not iron deficient'}",
            values,
            label,
        )
        for label in (1, 0)
        for name, values in shapes.items()
    ]


def standardized(values: pd.Series, cohort: pd.DataFrame) -> torch.Tensor:
    """One woman's values as the model reads them at the cohort's hospital."""
    mean, std = standardization(cohort)
    return torch.tensor(((values - mean) / std).to_numpy(dtype=np.float32))


def with_planted(cohort: pd.DataFrame, canary: Canary) -> pd.DataFrame:
    """The cohort with the canary in the place of the first woman of its label
    whose place is trained on. The split keeps its rows, as it depends on the
    labels only; and without the noise not every place is trained on, as the
    loader then drops the same last, smaller batch every round."""
    for place in cohort.index[cohort["iron_deficient"] == canary.iron_deficient]:
        planted = cohort.copy()
        planted.loc[place, FEATURES] = canary.values.to_numpy()
        row = standardized(canary.values, planted)
        batches = load_data(planted, CONFIG["batch-size"]).train
        if any(torch.isclose(batch, row).all(dim=1).any() for batch, _ in batches):
            return planted
    raise ValueError("No woman's place of the canary's label is trained on.")


def loss_of(net: Net, features: torch.Tensor, label: torch.Tensor) -> torch.Tensor:
    """The record's loss under a model, without dropout."""
    net.eval()
    loss: torch.Tensor = nn.BCEWithLogitsLoss()(net(features), label)
    return loss


def step_along_gradient(
    sent: Net, received: Net, features: torch.Tensor, label: torch.Tensor
) -> float:
    """How far the update moved against the record's gradient at the model
    sent, the gradient clipped as the training clips it."""
    gradients = torch.autograd.grad(
        loss_of(sent, features, label), list(sent.parameters())
    )
    norm = torch.sqrt(
        torch.stack([(gradient**2).sum() for gradient in gradients]).sum()
    )
    clip = min(1.0, MAX_GRADIENT_NORM / float(norm))
    return -sum(
        float((gradient * clip * (after.detach() - before.detach())).sum())
        for gradient, before, after in zip(
            gradients, sent.parameters(), received.parameters(), strict=True
        )
    )


@functools.cache
def worlds(canary_at: int) -> tuple[int, Canary, dict[bool, list[pd.DataFrame]]]:
    """Among the hospitals that train, the smallest one's place, a canary, and
    their cohorts with her and without her."""
    everyone = cycle_cohorts()
    cohorts = [everyone[at] for at in training(everyone)]
    smallest = min(range(len(cohorts)), key=lambda at: len(cohorts[at]))
    canary = canaries(cohorts[smallest])[canary_at]
    planted = with_planted(cohorts[smallest], canary)
    return (
        smallest,
        canary,
        {
            True: [*cohorts[:smallest], planted, *cohorts[smallest + 1 :]],
            False: cohorts,
        },
    )


def statistics(run: tuple[int, bool, int, bool]) -> tuple[float, float, float]:
    """One run's statistics of a canary, in STATISTICS order: the run with her
    or without, by its seed, with the noise per record or without it."""
    canary_at, planted, seed, noisy = run
    torch.set_num_threads(1)
    smallest, canary, cohorts = worlds(canary_at)
    features = standardized(canary.values, cohorts[False][smallest]).unsqueeze(0)
    label = torch.tensor([float(canary.iron_deficient)])
    # Each run draws its own batches and noise, with her or without.
    randomness = torch.Generator().manual_seed(2 * seed + planted) if noisy else None
    drop = gradient = last = 0.0
    for sent, updates, _ in rounds(cohorts[planted], seed, randomness):
        received = updates[smallest]
        gradient += step_along_gradient(sent, received, features, label)
        with torch.no_grad():
            last = float(loss_of(received, features, label))
            drop += float(loss_of(sent, features, label)) - last
    return drop, -last, gradient


def detected(seeds: Iterable[int], *, noisy: bool) -> float:
    """The share of pairs, a run with the first canary and a run without her,
    that the startup puts in the right order by her loss drop in the update of
    the smallest hospital that trains: 0.5 is guessing, 1.0 is telling every time."""
    trained_on, drops = [], []
    for planted in (True, False):
        for seed in seeds:
            trained_on.append(planted)
            drops.append(statistics((0, planted, seed, noisy))[0])
    return float(roc_auc_score(trained_on, drops))


def upper_bound(count: int, trials: int, error: float) -> float:
    """Clopper-Pearson's upper bound on a rate seen `count` times in `trials`."""
    if count == trials:
        return 1.0
    return float(beta.ppf(1 - error, count + 1, trials - count))


def epsilon_at_least(
    false_positives: int, false_negatives: int, trials: int, error: float
) -> float:
    """The epsilon the two error counts rule out anything below (Nasr et al.
    2023, Eq. 9), each rate at its upper bound with probability 1 - error."""
    positive = upper_bound(false_positives, trials, error)
    negative = upper_bound(false_negatives, trials, error)
    return max(
        0.0,
        *(
            math.log(numerator / denominator)
            for numerator, denominator in (
                (1 - positive - DELTA, negative),
                (1 - negative - DELTA, positive),
            )
            if numerator > 0
        ),
    )


def audited(with_her: Numbers, without: Numbers) -> float:
    """The lower bound on epsilon from one statistic: the threshold that gives
    the best bound on the first half of the runs, judged on the second half."""
    half = len(with_her) // 2
    error = (1 - CONFIDENCE) / 2

    def bound(threshold: float, inside: Numbers, outside: Numbers) -> float:
        return epsilon_at_least(
            int((outside > threshold).sum()),
            int((inside <= threshold).sum()),
            len(inside),
            error,
        )

    thresholds = np.unique(np.concatenate([with_her[:half], without[:half]]))
    best = max(
        thresholds, key=lambda at: bound(float(at), with_her[:half], without[:half])
    )
    return bound(float(best), with_her[half:], without[half:])


def main() -> None:
    names = [canary.name for canary in canaries(worlds(0)[2][False][worlds(0)[0]])]
    with Pool(min(8, os.cpu_count() or 1)) as pool:
        results = {
            (at, planted): np.array(
                pool.map(
                    statistics,
                    [(at, planted, seed, True) for seed in range(RUNS)],
                    chunksize=25,
                )
            )
            for at in range(len(names))
            for planted in (True, False)
        }
    print(f"{RUNS} runs a side, with the noise per record")
    print(
        f"{'canary':<44} {'statistic':<10} | AUC   | found at 1% false alarms"
        " | epsilon at least"
    )
    for at, name in enumerate(names):
        for column, statistic in enumerate(STATISTICS):
            with_her = results[(at, True)][:, column]
            without = results[(at, False)][:, column]
            auc = roc_auc_score(
                [True] * RUNS + [False] * RUNS, np.concatenate([with_her, without])
            )
            found = float((with_her > np.quantile(without, 0.99)).mean())
            print(
                f"{name:<44} {statistic:<10} | {auc:.3f} | {found:>24.3f}"
                f" | {audited(with_her, without):.2f}"
            )


if __name__ == "__main__":
    main()
