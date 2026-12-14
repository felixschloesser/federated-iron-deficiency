"""A federated run simulated without Flower: each hospital trains as the
ClientApp trains it, and the hospitals' weights are averaged as FedAvg averages
them. A run can also train without the noise per record, which is what a
hospital training alone does, and what every hospital did before the noise."""

import copy
import tomllib
from collections.abc import Callable, Iterator
from functools import reduce
from pathlib import Path
from typing import Literal, NamedTuple

import pandas as pd
import torch
from opacus.data_loader import DPDataLoader
from torch import nn

from ml.cohort import MIN_PAST_PATIENTS
from ml.final_model import Net
from ml.training import dataset_size, run_noise, train
from ml.validation import SEED, load_data

CONFIG = tomllib.loads(Path("pyproject.toml").read_text())["tool"]["flwr"]["app"][
    "config"
]


# How a hospital with randomness trains, each adding one part of DP-SGD to the
# one before: "shuffled", its batches shuffled and nothing clipped or noised, as
# training without protection is; "sampled", with DP-SGD's random batches (each
# record joins each step at random); "clipped", with its clipping too; "noise",
# with its noise too, as the ClientApp trains. Measurements show what each part
# adds.
Protection = Literal["shuffled", "sampled", "clipped", "noise"]


# How a simulated hospital derives its noise for a round: as the ClientApp does,
# unless an analysis derives it otherwise (analysis/epsilon.py, at other budgets).
noise_of: Callable[..., float] = run_noise


def training(cohorts: list[pd.DataFrame]) -> list[int]:
    """Which hospitals train: those whose cohort holds enough past patients. The
    others fetch the model the run ends with."""
    return [at for at, cohort in enumerate(cohorts) if len(cohort) >= MIN_PAST_PATIENTS]


class Round(NamedTuple):
    """What the startup holds of one round: the model it sent, each hospital's
    update, and their average, the next round's model."""

    sent: Net
    updates: list[Net]
    average: Net


def averaged(
    weights: list[dict[str, torch.Tensor]], examples: list[int]
) -> dict[str, torch.Tensor]:
    """The hospitals' weights averaged by their training examples, as FedAvg
    averages them."""
    return {
        name: reduce(
            torch.add,
            [
                state[name] * count
                for state, count in zip(weights, examples, strict=True)
            ],
        )
        / sum(examples)
        for name in weights[0]
    }


def trained(
    net: Net,
    cohort: pd.DataFrame,
    seed: int,
    randomness: torch.Generator | None,
    *,
    epochs: int = CONFIG["local-epochs"],
    split: int = SEED,
    rounds: int = CONFIG["num-server-rounds"],
    protection: Protection = "noise",
) -> dict[str, torch.Tensor]:
    """One hospital's round, as the ClientApp trains it: dropout seeded, the
    cohort loaded afresh, and the batches and the noise drawn from `randomness`,
    which a hospital seeds itself and a measurement seeds per run, at the noise
    the ClientApp derives for a run of `rounds` rounds. Without
    `randomness` the round trains without the noise: every round shuffles the
    cohort from the same seed and trains on its full batches. With
    `randomness`, `protection` says which of the noise, the clipping and the
    random batches the round keeps (Protection)."""
    torch.manual_seed(seed)
    batches = load_data(cohort, CONFIG["batch-size"], split).train
    if randomness is not None and protection in ("clipped", "noise"):
        noise = (
            noise_of(batches=len(batches), epochs=epochs, rounds=rounds, trained=0)
            if protection == "noise"
            else 0.0
        )
        train(
            net,
            batches,
            randomness,
            noise,
            epochs=epochs,
            lr=CONFIG["learning-rate"],
            weight_decay=CONFIG["weight-decay"],
        )
        return net.state_dict()
    if randomness is not None:
        batches.generator = randomness
    loader = (
        DPDataLoader.from_data_loader(batches, generator=randomness)
        if randomness is not None and protection == "sampled"
        else batches
    )
    net.train()
    criterion = nn.BCEWithLogitsLoss()
    optimiser = torch.optim.Adam(
        net.parameters(),
        lr=CONFIG["learning-rate"],
        weight_decay=CONFIG["weight-decay"],
    )
    for _ in range(epochs):
        for features, labels in loader:
            if len(labels) == 0:  # A random draw can come up empty.
                continue
            optimiser.zero_grad()
            criterion(net(features), labels).backward()
            optimiser.step()
    return net.state_dict()


def with_weights(state: dict[str, torch.Tensor]) -> Net:
    """A network holding the given weights."""
    net = Net()
    net.load_state_dict(state)
    return net


def rounds(
    cohorts: list[pd.DataFrame],
    seed: int,
    randomness: torch.Generator | None,
    *,
    epochs: int = CONFIG["local-epochs"],
    number: int = CONFIG["num-server-rounds"],
    split: int = SEED,
    protection: Protection = "noise",
) -> Iterator[Round]:
    """FedAvg over the hospitals for `number` rounds, one Round at a time;
    without `randomness`, without the noise; with it, at the given protection
    (trained)."""
    torch.manual_seed(seed)
    model = Net()
    examples = [dataset_size(load_data(cohort, seed=split).train) for cohort in cohorts]
    for _ in range(number):
        updates = [
            trained(
                copy.deepcopy(model),
                cohort,
                seed,
                randomness,
                epochs=epochs,
                split=split,
                rounds=number,
                protection=protection,
            )
            for cohort in cohorts
        ]
        average = with_weights(averaged(updates, examples))
        yield Round(model, [with_weights(update) for update in updates], average)
        model = average


def federated(
    cohorts: list[pd.DataFrame], seed: int, randomness: torch.Generator | None
) -> Net:
    """The model a run ends with."""
    *_, last = rounds(cohorts, seed, randomness)
    return last.average
