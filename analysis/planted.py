"""A planted record: an audit of what one hospital's update tells the startup
about one woman (the report's issue A: L4 and D1), and what
tests/quality/privacy/shared/test_planted_record.py asserts.

The design is the privacy audit's (Jagielski et al. 2020): one artificial
record, a canary, takes the place of an ordinary woman in the training split
of the smallest hospital that trains, the run is trained many times with her and many
times without, and an attacker in the startup's place computes a statistic of
her record from each run. The two worlds differ by replacing one record, as
theirs do.

Canaries: every value at the highest, or at the lowest, her hospital's cohort
holds; and the direction in which the cohort varies least, scaled to the
largest row (Jagielski et al.'s ClipBKD). Each with either label. These a
laboratory could hold. Two more lie ten times as far out, which none could:
they ask how much of the budget an attack can use.

Statistics, of each round's model sent and update received:
- loss drop: how much her loss drops from the model sent to the update, summed
  over the rounds;
- loss: minus her loss under the last update, the loss attack that Carlini et
  al. (2022) attribute to Yeom et al. (2018);
- gradient: the inner product of her clipped gradient at the model sent with
  the step the update took, summed over the rounds, as white-box audits score
  (Nasr et al. 2023);
- learned: the steps of every round projected on the direction in which runs
  with her differ from runs without, which half of the runs teach and the
  other half judges.
The attacker knows her values and her label, more than the startup has.

Reported per canary and statistic, with the noise per record of ml/hospital/training.py:
the share of pairs, a run with her and a run without, put in the right order
(AUC; 0.5 is guessing); the share of runs with her above the statistic that 1
in 100 runs without her exceeds, which Carlini et al. ask for in place of an
average; and a lower bound on epsilon, at 95% confidence (Nasr et al. 2023, Eq.
9, with Clopper-Pearson bounds). The bound's threshold is chosen on the first
half of the runs and the bound computed on the second (Jagielski et al., Sec.
3), with the 95% shared among all the canaries and statistics tried. With 500
runs a side to judge by, no attack could certify more than about 4.

How to read the bound. An epsilon for adding or removing a record, which is
what Opacus counts, allows up to twice as much for replacing one, which is what
is measured. And the bound is on everything a record touches on its way into an
update, the standardization included, not on the noise alone.

Every run starts from the same model, as the startup sends that model and
chooses its seed. From random starting models the same attacks find less
(Jagielski et al., Table 2: three to seven times less certified).

Measured on the pinned NHANES revision (2026-12-14), at the smallest hospital
that trains (620 past patients, at the noise of 2.97 it derives so that one run
spends an epsilon of ln 10 / 2, about 1.15), 40 tries:
- no canary is found in more than 0.55 of pairs, the far-out ones included, and
  no epsilon is certified. At the fixed noise of 1.0 before (one run's epsilon
  6.2) it was 0.60, and none either;
- as before the fixed reference values, each hospital standardizing by its own
  training split, the two far-out canaries are found in 0.79 and 0.78 of pairs
  by the learned statistic, certifying an epsilon of 0.79; at the noise of 1.0
  it was 0.998 and 3.6, near the most this audit can. One of them the model is sure
  of, so she has no gradient for the noise to hide: she inflated a std of her
  hospital to more than three times, which changed how the model read every
  other record there. That is why the standardization is fixed now
  (ml.shared.cohort.REFERENCE).
The audit trains the honest model: a model the startup built to single a record
out is not tried.

Each part of the protection in turn (2026-12-14), the loss-drop statistic
(detected(), first column of observed()), 200 runs a side, for the average
canary (AVERAGE), the highest-values one (index 0) and a far-out one (index 6,
far out, iron deficient); protection "shuffled" / "sampled" / "clipped" /
"noise": average 1.000, 0.496, 0.510, 0.545; highest values 1.000, 0.829,
0.618, 0.508; far out 1.000, 0.945, 0.860, 0.548. Random batches alone hide an
average record, clipping cuts the outlier's push, and only the noise hides a
record far out.

1,000 runs a side: about twenty-two minutes on eight cores."""

import functools
import math
import os
from collections.abc import Iterable
from multiprocessing import Pool
from multiprocessing.pool import Pool as PoolType
from typing import Literal, NamedTuple

import numpy as np
import numpy.typing as npt
import pandas as pd
import torch
from scipy.stats import beta
from sklearn.metrics import roc_auc_score
from torch import nn

from analysis.simulation import CONFIG, rounds
from analysis.simulation import Protection as WithRandomness
from ml.hospital.training import DELTA, MAX_GRADIENT_NORM
from ml.shared import validation
from ml.shared.cohort import FEATURES
from ml.shared.dataset import cohorts as cycle_cohorts
from ml.shared.final_model import Net
from ml.shared.validation import SEED, load_data, split_frames, standardization

STATISTICS = ("loss drop", "loss", "gradient", "learned")
# How many times as far from the cohort's mean the far-out canaries lie.
FAR = 10
RUNS = 1000
CONFIDENCE = 0.95

# How a run is trained: "none" without randomness, so every run is the same,
# or with randomness at one of the simulation's protections.
Protection = Literal["none", WithRandomness]

Numbers = npt.NDArray[np.float64]
Steps = npt.NDArray[np.float32]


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
    """The planted records tried; the first is the one the test plants. The
    first six are records a laboratory could hold. The last two are not: they
    lie ten times as far out along the least-varying direction, to ask how much
    of the budget an attack can use, not how exposed a real woman is."""
    direction = least_varying(cohort)
    shapes = {
        "highest values": cohort[FEATURES].max(),
        "lowest values": cohort[FEATURES].min(),
        "least-varying direction": direction,
    }
    far = cohort[FEATURES].mean() + FAR * (direction - cohort[FEATURES].mean())
    return [
        Canary(
            f"{name}, {'iron deficient' if label else 'not iron deficient'}",
            values,
            label,
        )
        for label in (1, 0)
        for name, values in shapes.items()
    ] + [
        Canary(
            f"far out, {'iron deficient' if label else 'not iron deficient'}",
            far,
            label,
        )
        for label in (1, 0)
    ]


def standardized(values: pd.Series) -> torch.Tensor:
    """One woman's values as the model reads them."""
    mean, std = standardization()
    return torch.tensor(((values - mean) / std).to_numpy(dtype=np.float32))


def own_statistics(cohort: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """The mean and std of a cohort's training split: what each hospital
    standardized with before the fixed reference values."""
    rows = validation.split_frames(cohort, validation.SEED).train[FEATURES]
    return rows.mean(), rows.std().replace(0, 1.0)


def read_by[Values: (pd.DataFrame, pd.Series)](
    values: Values, own: tuple[pd.Series, pd.Series]
) -> Values:
    """Values rescaled so that the fixed standardization reads them as a
    standardization with `own` mean and std would have."""
    mean, std = standardization()
    rescaled = values.copy()
    rescaled[FEATURES] = (values[FEATURES] - own[0]) / own[1] * std + mean
    return rescaled


def trained_on(values: pd.Series, iron_deficient: int, seed: int = SEED) -> bool:
    """Whether a record with these FEATURES values and label falls in the
    training split: the split's own rule, applied to the record alone, because the
    audit plants its canary by it."""
    record = pd.DataFrame(
        [{**values[FEATURES].to_dict(), "iron_deficient": iron_deficient}]
    )
    return not split_frames(record, seed).train.empty


def in_training(canary: Canary) -> Canary:
    """The canary, nudged in its first value by the least amount that puts her
    in the training split: a record's split follows its own values
    (ml/shared/validation.py), and a canary outside training would never be trained on.
    The nudge, a millionth at most, moves no other record."""
    for step in range(10_000):
        values = canary.values.copy()
        values[FEATURES[0]] += step * 1e-10
        nudged = canary._replace(values=values)
        if trained_on(values, nudged.iron_deficient, SEED):
            return nudged
    raise ValueError("No nudge puts the canary in the training split.")


def with_planted(cohort: pd.DataFrame, canary: Canary) -> pd.DataFrame:
    """The cohort with the canary in the place of the first woman of its label
    whose place is trained on. Her split follows her values (in_training), and
    no other record's moves; without the noise not every place is trained on,
    as the loader then drops the same last, smaller batch every round."""
    for place in cohort.index[cohort["iron_deficient"] == canary.iron_deficient]:
        planted = cohort.copy()
        planted.loc[place, FEATURES] = canary.values.to_numpy()
        row = standardized(canary.values)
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
    # A record the model is already sure of has no gradient to clip.
    clip = min(1.0, MAX_GRADIENT_NORM / float(norm)) if float(norm) > 0 else 1.0
    return -sum(
        float((gradient * clip * (after.detach() - before.detach())).sum())
        for gradient, before, after in zip(
            gradients, sent.parameters(), received.parameters(), strict=True
        )
    )


# Whether this process reads every cohort as before the fixed reference values,
# each hospital by the mean and std of its own training split.
OWN_STANDARDIZATION = False


def standardize_by_own() -> None:
    """For a pool's workers: audit the standardization as it was."""
    global OWN_STANDARDIZATION
    OWN_STANDARDIZATION = True


# The canary index that stands for the average canary, which is no part of
# canaries(): the audit's tries stay those its numbers were measured with.
AVERAGE = -1


def average_canary(cohort: pd.DataFrame) -> Canary:
    """A planted record at the cohort's median values, iron deficient: an
    ordinary woman rather than an outlier. Without protection she is found as
    surely as the outlier, with her batches shuffled as without (AUC 1.000
    over 200 runs a side, 2026-12-14). DP-SGD's random batches alone hide her
    (0.496), where the outlier is still found in 0.829 of pairs; with the
    noise, she is as hidden (0.545)."""
    return Canary("median values, iron deficient", cohort[FEATURES].median(), 1)


@functools.cache
def worlds(canary_at: int) -> tuple[int, Canary, dict[bool, list[pd.DataFrame]]]:
    """Among the hospitals that train, the smallest one's place, a canary, and
    their cohorts with her and without her."""
    everyone = cycle_cohorts()
    cohorts = everyone
    smallest = min(range(len(cohorts)), key=lambda at: len(cohorts[at]))
    canary = in_training(
        average_canary(cohorts[smallest])
        if canary_at == AVERAGE
        else canaries(cohorts[smallest])[canary_at]
    )
    with_her = [
        *cohorts[:smallest],
        with_planted(cohorts[smallest], canary),
        *cohorts[smallest + 1 :],
    ]
    if OWN_STANDARDIZATION:
        # The startup reads her record as the hospital would without her.
        canary = canary._replace(
            values=read_by(canary.values, own_statistics(cohorts[smallest]))
        )
        with_her = [read_by(cohort, own_statistics(cohort)) for cohort in with_her]
        cohorts = [read_by(cohort, own_statistics(cohort)) for cohort in cohorts]
    return smallest, canary, {True: with_her, False: cohorts}


def observed(run: tuple[int, bool, int, Protection]) -> tuple[list[float], Steps]:
    """What the startup has of a canary after one run: the three fixed
    statistics, in STATISTICS order, and the step each round's update took from
    the model sent, every weight of every round in one row. The run is with her
    or without, by its seed, trained with the given protection."""
    canary_at, planted, seed, protection = run
    torch.set_num_threads(1)
    smallest, canary, cohorts = worlds(canary_at)
    features = standardized(canary.values).unsqueeze(0)
    label = torch.tensor([float(canary.iron_deficient)])
    # Each run draws its own batches and noise, with her or without. Every run
    # starts from the same model: the startup sends it and chooses its seed, so
    # it knows where each hospital's training began.
    randomness = (
        None
        if protection == "none"
        else torch.Generator().manual_seed(2 * seed + planted)
    )
    drop = gradient = last = 0.0
    steps = []
    for sent, updates, _ in rounds(
        cohorts[planted],
        CONFIG["model-seed"],
        randomness,
        # Without randomness the protection is not read.
        protection="shuffled" if protection == "none" else protection,
    ):
        received = updates[smallest]
        gradient += step_along_gradient(sent, received, features, label)
        with torch.no_grad():
            last = float(loss_of(received, features, label))
            drop += float(loss_of(sent, features, label)) - last
            steps += [
                (after - before).flatten()
                for before, after in zip(
                    sent.parameters(), received.parameters(), strict=True
                )
            ]
    return [drop, -last, gradient], torch.cat(steps).numpy()


def learned(with_her: Steps, without: Steps) -> Numbers:
    """The statistic the runs themselves teach: each run's steps projected on
    the direction in which runs with her differ from runs without, every weight
    weighed by how little it varies otherwise. For a shift hidden in noise this
    projection is the best test there is. The direction is learned on the first
    half of the runs, so only the second half may judge it."""
    half = len(with_her) // 2
    shift = with_her[:half].mean(axis=0) - without[:half].mean(axis=0)
    spread = (with_her[:half].var(axis=0) + without[:half].var(axis=0)) / 2
    direction = (shift / (spread + 1e-12)).astype(np.float64)
    scores: Numbers = np.concatenate([with_her, without]).astype(np.float64) @ direction
    return scores


def detected(
    seeds: Iterable[int], *, protection: Protection, canary_at: int = 0
) -> float:
    """The share of pairs, a run with the canary (the first, unless another is
    named) and a run without her,
    that the startup puts in the right order by her loss drop in the update of
    the smallest hospital that trains: 0.5 is guessing, 1.0 is telling every time."""
    trained_on, drops = [], []
    for planted in (True, False):
        for seed in seeds:
            trained_on.append(planted)
            drops.append(observed((canary_at, planted, seed, protection))[0][0])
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


def audited(with_her: Numbers, without: Numbers, tries: int) -> float:
    """The lower bound on epsilon from one statistic: the threshold that gives
    the best bound on the first half of the runs, judged on the second half.
    The confidence is shared among the `tries` canaries and statistics tried,
    as the bound of Jagielski et al. holds for one test fixed beforehand."""
    half = len(with_her) // 2
    error = (1 - CONFIDENCE) / 2 / tries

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


def report(pool: PoolType, at: int, name: str, tries: int) -> None:
    """Print one canary's lines: every statistic, judged on the second half of
    the runs; `tries` is how many lines the whole audit prints."""
    half = RUNS // 2
    fixed, steps = {}, {}
    for planted in (True, False):
        runs = pool.map(
            observed,
            [(at, planted, seed, "noise") for seed in range(RUNS)],
            chunksize=25,
        )
        fixed[planted] = np.array([run[0] for run in runs])
        steps[planted] = np.stack([run[1] for run in runs])
    taught = learned(steps[True], steps[False])
    for column, statistic in enumerate(STATISTICS):
        if statistic == "learned":
            with_her, without = taught[:RUNS], taught[RUNS:]
        else:
            with_her = fixed[True][:, column]
            without = fixed[False][:, column]
        auc = roc_auc_score(
            [True] * half + [False] * half,
            np.concatenate([with_her[half:], without[half:]]),
        )
        found = float((with_her[half:] > np.quantile(without[half:], 0.99)).mean())
        print(
            f"{name:<44} {statistic:<10} | {auc:.3f} | {found:>24.3f}"
            f" | {audited(with_her, without, tries):.2f}"
        )


def main() -> None:
    names = [canary.name for canary in canaries(worlds(0)[2][False][worlds(0)[0]])]
    workers = min(8, os.cpu_count() or 1)
    far = [at for at, name in enumerate(names) if name.startswith("far out")]
    tries = (len(names) + len(far)) * len(STATISTICS)
    print(
        f"{RUNS} runs a side, with the noise per record; every number is from the"
        f" second {RUNS // 2} runs a side"
    )
    print(
        f"{'canary':<44} {'statistic':<10} | AUC   | found at 1% false alarms"
        " | epsilon at least"
    )
    with Pool(workers) as pool:
        for at, name in enumerate(names):
            report(pool, at, name, tries)
    print(
        "\nthe far-out canaries as before the fixed reference values, every hospital"
        " standardizing by its own training split:"
    )
    with Pool(workers, initializer=standardize_by_own) as pool:
        for at in far:
            report(pool, at, names[at], tries)


if __name__ == "__main__":
    main()
