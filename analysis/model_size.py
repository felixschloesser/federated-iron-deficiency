"""Would a smaller model buy more privacy? The product's network has 3,073
weights, a logistic regression on the same 14 values has 15, and without noise
the two are equally accurate. If the small model takes more noise for the same
harm, the budget of a run can come down without the hospitals' models getting
worse.

Whether a model's size is what decides this is disputed. The noise's length
grows with the square root of the number of weights, and small models are
widely held to train better with it (Ponomareva et al. 2023, p. 51); but Abadi
et al. (2016, p. 314) found larger networks more tolerant of noise, and Tramèr
and Boneh (2021, Sec. 4) write that "smaller models are not easier to train
privately" and put a simple model's advantage down to how fast it converges.
So this measures; it does not explain.

Three models, each trained as the product trains (ml/training.py: the same
clipping, batches and rounds) by the hospitals with enough past patients, at
several learning rates, as a small model needs larger steps, and several noise
levels. Per row: each hospital's AUROC on the rows it held out, minus that of
the product's network trained on its cohort alone without noise, which is what
the hospital could have instead (analysis/alone.py); mean over 20 redrawn
splits. And the budget epsilon one run spends on each training hospital
(analysis/noise.py).

The learning rate is chosen by looking at these same rows, so the best row of a
model flatters it a little. The product's model does not change.

Measured on the pinned NHANES revision with the fixed reference values
(2026-12-13), large, medium and small hospital, all three training. The
product's network at its learning rate of 0.01: -0.005, +0.007 and +0.007 at a
noise of 1.0 (epsilon 2.2, 5.4 and 6.2), -0.010, +0.004 and +0.003 at 2.0
(epsilon 0.6, 1.7 and 2.0), -0.021, -0.006 and -0.007 at 4.0. A learning rate
of 0.03 no longer helps it: -0.010, +0.006 and +0.002 at 1.0. The logistic
regression at a learning rate of 0.03: -0.001, +0.017 and +0.011 without
noise; -0.001, +0.014 and +0.010 at 2.0; -0.004, +0.009 and +0.009 at 4.0
(epsilon 0.3, 0.7 and 0.8). So the smaller model holds at four times the
noise what the product's network holds at 1.0, by margins within this script's
run-to-run spread; the large hospital, whose cohort trains well alone, loses a
little with either. On the earlier split, one NHANES cycle per hospital with
the small one only fetching, the learning rate bought most of what the smaller
model did. The product now derives its noise per hospital, 1.36 to 2.97
(analysis/noise.py); this script was not rerun at those."""

import copy
from collections.abc import Callable

import numpy as np
import pandas as pd
import torch
from torch import nn

from analysis.alone import SEEDS, alone, held_out_auroc
from analysis.noise import batches_of
from analysis.simulation import CONFIG, averaged, training
from ml import training as product
from ml.cohort import FEATURES
from ml.dataset import CYCLES, cohorts
from ml.final_model import Net
from ml.training import dataset_size, train
from ml.validation import load_data

LEARNING_RATES = (0.01, 0.03, 0.1)
LEVELS = (None, 1.0, 2.0, 4.0)


class Logistic(nn.Module):
    """A logistic regression on the model's inputs."""

    def __init__(self) -> None:
        super().__init__()
        self.linear = nn.Linear(len(FEATURES), 1)

    def forward(self, features: torch.Tensor) -> torch.Tensor:
        logits: torch.Tensor = self.linear(features)
        return logits.squeeze(-1)


class Small(nn.Module):
    """One hidden layer of 8."""

    def __init__(self) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(len(FEATURES), 8), nn.ReLU(), nn.Linear(8, 1)
        )

    def forward(self, features: torch.Tensor) -> torch.Tensor:
        logits: torch.Tensor = self.net(features)
        return logits.squeeze(-1)


MODELS: dict[str, Callable[[], nn.Module]] = {
    "logistic regression": Logistic,
    "one hidden layer of 8": Small,
    "the product's network": Net,
}


def federated(
    make: Callable[[], nn.Module],
    trainers: list[pd.DataFrame],
    seed: int,
    learning_rate: float,
    *,
    noise: float | None,
) -> nn.Module:
    """The model a run of the training hospitals ends with."""
    randomness = torch.Generator().manual_seed(seed)
    torch.manual_seed(seed)
    model = make()
    examples = [dataset_size(load_data(cohort, seed=seed).train) for cohort in trainers]
    for _ in range(CONFIG["num-server-rounds"]):
        updates = []
        for cohort in trainers:
            local = copy.deepcopy(model)
            torch.manual_seed(seed)
            batches = load_data(cohort, CONFIG["batch-size"], seed).train
            if noise is not None:
                train(
                    local,
                    batches,
                    randomness,
                    noise,
                    epochs=CONFIG["local-epochs"],
                    lr=learning_rate,
                    weight_decay=CONFIG["weight-decay"],
                )
            else:
                local.train()
                criterion = nn.BCEWithLogitsLoss()
                optimiser = torch.optim.Adam(
                    local.parameters(),
                    lr=learning_rate,
                    weight_decay=CONFIG["weight-decay"],
                )
                for _ in range(CONFIG["local-epochs"]):
                    for features, labels in batches:
                        optimiser.zero_grad()
                        criterion(local(features), labels).backward()
                        optimiser.step()
            updates.append(local.state_dict())
        model.load_state_dict(averaged(updates, examples))
    return model


def spent_at(noise: float, cohort_size: int) -> float:
    """The epsilon one default run spends on a cohort of that size at `noise`."""
    batches = batches_of(cohort_size)
    steps = CONFIG["num-server-rounds"] * CONFIG["local-epochs"] * batches
    return product.budget(noise, batches, steps)


def main() -> None:
    all_cohorts = cohorts()
    trainers = [all_cohorts[at] for at in training(all_cohorts)]
    own = np.array(
        [
            [
                held_out_auroc(alone(cohort, seed), cohort, seed)
                for cohort in all_cohorts
            ]
            for seed in SEEDS
        ]
    )
    print(
        f"difference to the product's network trained alone, mean over {len(SEEDS)}"
        f" splits ({', '.join(CYCLES)}); epsilon for the training hospitals"
    )
    for name, make in MODELS.items():
        weights = sum(parameter.numel() for parameter in make().parameters())
        print(f"\n{name}, {weights} weights")
        for learning_rate in LEARNING_RATES:
            for level in LEVELS:
                scores = np.array(
                    [
                        [
                            held_out_auroc(
                                federated(
                                    make,
                                    trainers,
                                    seed,
                                    learning_rate,
                                    noise=level,
                                ),
                                cohort,
                                seed,
                            )
                            for cohort in all_cohorts
                        ]
                        for seed in SEEDS
                    ]
                )
                spent = (
                    "none"
                    if level is None
                    else ", ".join(
                        f"{spent_at(level, len(cohort)):.1f}" for cohort in trainers
                    )
                )
                print(
                    f"  learning rate {learning_rate:<5} noise"
                    f" {'none' if level is None else level:<4} | "
                    + ", ".join(
                        f"{value:+.3f}" for value in (scores - own).mean(axis=0)
                    )
                    + f" | {spent}"
                )


if __name__ == "__main__":
    main()
