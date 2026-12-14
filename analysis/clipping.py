"""Which clipping length (ml.training.MAX_GRADIENT_NORM, the most any one
record's gradient may weigh in a step) trains the best model at a fixed privacy
budget, chosen once on public data.

Why public data: the clipping length changes no epsilon, only how much signal
survives the noise, but every run on a hospital's cohort to compare lengths
would spend that cohort's budget. So the lengths are compared on the eligible
women of NHANES 2021–2023 (ml.dataset.NEW_CYCLE_YEAR), a cycle no hospital
trains on, with the cohorts' eligibility, features, label and standardization.

How: for the whole public cohort and random samples of it the size of the two
smaller hospitals' (620 and 855), the noise multiplier at which one default run
spends an epsilon of ln 10 / 2 at ml.training.DELTA (half a tenfold promise,
two runs per patient; ml.training.budget's accounting), found by bisection.
With that noise, one hospital trains alone at each length over 50 redrawn
splits (and samples), the split's seed also seeding the model, batches and
noise; per length the validation AUROC, mean ± standard error, and its paired
difference to 1.0. Without the noise (and without clipping) is the ceiling.

Run: uv run --frozen python -m analysis.clipping (about two minutes).

Measured (2026-12-14), the noise per size and, with the run configuration's
weight decay, mean AUROC ± standard error at clipping lengths 1.0 / 0.1 / 0.01
and the ceiling without noise: 620 rows, noise 2.96: 0.689 ± 0.015 / 0.691 /
0.700, ceiling 0.801; 855 rows, noise 2.61: 0.739 ± 0.011 / 0.746 / 0.762,
ceiling 0.809; 1,289 rows (the whole public cohort), noise 2.19: 0.790 ±
0.005 / 0.797 / 0.811, ceiling 0.814. 2.0 and 4.0 do worse at every size
(4.0 by 0.03 to 0.07); 0.001 collapses to about 0.55.

Every length from 0.1 to 1.0 lies within one standard error of 1.0's mean, so
1.0 stays. Below 0.1 the clipping length is no longer what is measured:
without weight decay every length from 0.001 to 0.5 scores the same, within
0.005 of 1.0, because once every record's gradient is clipped Adam undoes the
scale; with weight decay, which Adam adds to the noisy gradient unclipped, a
shorter length is a stronger weight decay, which helps at 0.01 and ruins the
model at 0.001. Whether a stronger weight decay helps under the noise is a
question for the run configuration, on public data too."""

import math

import numpy as np
import pandas as pd
import torch

from analysis.noise import budget
from analysis.simulation import CONFIG, trained
from ml import training as product
from ml.cohort import FEATURES, iron_deficient
from ml.dataset import NEW_CYCLE_YEAR, _load_cycles, in_cohort
from ml.final_model import Net
from ml.validation import evaluate, load_data

TARGET = math.log(10) / 2
LENGTHS = (0.001, 0.01, 0.1, 0.25, 0.5, 1.0, 2.0, 4.0)
SIZES = (620, 855, None)  # None: the whole public cohort.
SEEDS = range(50)
# The run configuration's weight decay, and none: Adam adds it to the noisy
# gradient unclipped, so the shorter the clipping length, the stronger it weighs.
DECAYS = (CONFIG["weight-decay"], 0.0)


def public_cohort() -> pd.DataFrame:
    """The eligible women of the cycle no hospital trains on, labelled as a
    training cohort is (ml.dataset.build_cohort)."""
    women = _load_cycles(NEW_CYCLE_YEAR)
    women = women[in_cohort(women)]
    return women.assign(
        iron_deficient=iron_deficient(women["LBXFER"], women["CRP"]).astype(int)
    )[FEATURES + ["iron_deficient"]].reset_index(drop=True)


def noise_for(cohort_size: int, target: float = TARGET) -> float:
    """The noise multiplier at which one default run spends `target` on a
    cohort of that size: more noise spends less, so bisect."""
    low, high = 0.5, 5.0
    while high - low > 1e-3:
        middle = (low + high) / 2
        low, high = (
            (middle, high) if budget(middle, cohort_size) > target else (low, middle)
        )
    return high


def validation_auroc(cohort: pd.DataFrame, seed: int, noisy: bool) -> float:
    """One hospital's default run alone on `cohort`, split by `seed`: the AUROC
    on its validation split."""
    torch.manual_seed(seed)
    model = Net()
    randomness = torch.Generator().manual_seed(seed) if noisy else None
    for _ in range(CONFIG["num-server-rounds"]):
        trained(model, cohort, seed, randomness, split=seed)
    return evaluate(model, load_data(cohort, seed=seed).validation).auroc


def main() -> None:
    public = public_cohort()
    print(
        f"public cohort: {len(public)} women, {public['iron_deficient'].mean():.1%}"
        f" iron deficient; target epsilon per run {TARGET:.3f} at delta"
        f" {product.DELTA}; validation AUROC, mean ± standard error over"
        f" {len(SEEDS)} splits; Δ: paired difference to length 1.0"
    )
    configured = product.NOISE_MULTIPLIER, product.MAX_GRADIENT_NORM
    try:
        for decay in DECAYS:
            CONFIG["weight-decay"] = decay
            print(f"\n== weight decay {decay} ==")
            for size in SIZES:
                lengths(public, len(public) if size is None else size)
    finally:
        product.NOISE_MULTIPLIER, product.MAX_GRADIENT_NORM = configured
        CONFIG["weight-decay"] = DECAYS[0]


def lengths(public: pd.DataFrame, rows: int) -> None:
    """Print the ceiling and each clipping length's AUROC on samples of `rows`."""

    def cohort(seed: int) -> pd.DataFrame:
        return public.sample(n=rows, random_state=seed).reset_index(drop=True)

    product.NOISE_MULTIPLIER = noise_for(rows)
    print(
        f"\n{rows} rows: noise {product.NOISE_MULTIPLIER:.3f}, spending"
        f" {budget(product.NOISE_MULTIPLIER, rows):.3f}"
    )
    ceiling = [validation_auroc(cohort(seed), seed, False) for seed in SEEDS]
    print(f"  no noise  : {np.mean(ceiling):.3f} ± {sem(ceiling):.3f}")
    scores = {}
    for length in LENGTHS:
        product.MAX_GRADIENT_NORM = length
        scores[length] = np.array(
            [validation_auroc(cohort(seed), seed, True) for seed in SEEDS]
        )
    for length, values in scores.items():
        difference = values - scores[1.0]
        print(
            f"  clip {length:<5}: {values.mean():.3f} ± {sem(values):.3f}"
            f"   Δ {difference.mean():+.3f} ± {sem(difference):.3f}"
        )


def sem(values: "list[float] | np.ndarray") -> float:
    """The standard error of the mean."""
    return float(np.std(values, ddof=1) / math.sqrt(len(values)))


if __name__ == "__main__":
    main()
