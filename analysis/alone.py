"""What the noise per record costs a hospital: its model from a federated run,
against the model it could train alone on its own cohort without noise, as it
then sends its weights to no one.

Varied: the noise (none, and several levels; ml/training.py trains with one of
them) and who trains (every hospital, or only those whose cohort holds
ml.cohort.MIN_PAST_PATIENTS, the others fetching the model). Each hospital's
AUROC on the rows it held out, test and validation split together, over 20
redrawn splits, the split's seed also seeding the models: the difference to
training alone, mean ± standard error.

This is a cost, not the benefit of training together: the three cohorts are
samples of one population, so what hospitals with different patients would
learn from each other cannot show here. One split alone misleads: on the split
of ml.validation.SEED the smallest hospital seemed to gain 0.06 without noise,
where over 20 splits it gains 0.02."""

import numpy as np
import numpy.typing as npt
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score
from torch import nn

from analysis.simulation import CONFIG, rounds, trained, training
from ml import training as product
from ml.dataset import CYCLES, cohorts
from ml.final_model import Net
from ml.validation import evaluate, load_data

SEEDS = range(20)
LEVELS = (None, 0.5, 1.0, 2.0)

Numbers = npt.NDArray[np.float64]


def held_out_auroc(model: nn.Module, cohort: pd.DataFrame, seed: int) -> float:
    """The model's AUROC on the rows the hospital did not train on."""
    splits = load_data(cohort, seed=seed)
    results = [evaluate(model, splits.test), evaluate(model, splits.validation)]
    return roc_auc_score(
        np.concatenate([result.labels for result in results]),
        np.concatenate([result.probabilities for result in results]),
    )


def alone(cohort: pd.DataFrame, seed: int) -> Net:
    """The network trained on one hospital's cohort, without the noise."""
    torch.manual_seed(seed)
    model = Net()
    for _ in range(CONFIG["num-server-rounds"]):
        trained(model, cohort, seed, None, split=seed)
    return model


def differences(
    all_cohorts: list[pd.DataFrame], trainers: list[int], *, noisy: bool
) -> Numbers:
    """Per split and hospital: the AUROC of the model `trainers` train together,
    minus that of the hospital's own model."""
    rows = []
    for seed in SEEDS:
        randomness = torch.Generator().manual_seed(seed) if noisy else None
        *_, last = rounds(
            [all_cohorts[at] for at in trainers], seed, randomness, split=seed
        )
        rows.append(
            [
                held_out_auroc(last.average, cohort, seed)
                - held_out_auroc(alone(cohort, seed), cohort, seed)
                for cohort in all_cohorts
            ]
        )
    return np.array(rows)


def main() -> None:
    all_cohorts = cohorts()
    configured = product.NOISE_MULTIPLIER
    groups = {
        "every hospital": list(range(len(all_cohorts))),
        "those with enough past patients": training(all_cohorts),
    }
    print(
        f"difference to training alone, mean ± standard error over {len(SEEDS)}"
        f" splits; hospitals: {', '.join(CYCLES)}"
    )
    try:
        for name, trainers in groups.items():
            print(
                f"\ntrained by {name} ({', '.join(list(CYCLES)[at] for at in trainers)}):"
            )
            for level in LEVELS:
                if level is not None:
                    product.NOISE_MULTIPLIER = level
                values = differences(all_cohorts, trainers, noisy=level is not None)
                errors = values.std(axis=0, ddof=1) / np.sqrt(len(SEEDS))
                print(
                    f"  noise {'none' if level is None else level:<4}: "
                    + ", ".join(
                        f"{mean:+.3f} ± {error:.3f}"
                        for mean, error in zip(values.mean(axis=0), errors, strict=True)
                    )
                )
    finally:
        product.NOISE_MULTIPLIER = configured


if __name__ == "__main__":
    main()
