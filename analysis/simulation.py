"""A federated run simulated without Flower: each hospital trains as the
ClientApp trains it, and the hospitals' weights are averaged as FedAvg averages
them. A run can also train without the noise per record, which is what a
hospital training alone does, and what every hospital did before the noise."""

import copy
import tomllib
from collections.abc import Iterator
from functools import reduce
from pathlib import Path
from typing import NamedTuple

import pandas as pd
import torch
from torch import nn

from ml.cohort import MIN_PAST_PATIENTS
from ml.final_model import Net
from ml.training import dataset_size, run_noise, train
from ml.validation import SEED, load_data

CONFIG = tomllib.loads(Path("pyproject.toml").read_text())["tool"]["flwr"]["app"][
    "config"
]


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
) -> dict[str, torch.Tensor]:
    """One hospital's round, as the ClientApp trains it: dropout seeded, the
    cohort loaded afresh, and the batches and the noise drawn from `randomness`,
    which a hospital seeds itself and a measurement seeds per run, at the noise
    the ClientApp derives for a run of `rounds` rounds. Without
    `randomness` the round trains without the noise: every round shuffles the
    cohort from the same seed and trains on its full batches."""
    torch.manual_seed(seed)
    batches = load_data(cohort, CONFIG["batch-size"], split).train
    if randomness is not None:
        noise = run_noise(batches=len(batches), epochs=epochs, rounds=rounds, trained=0)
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
    net.train()
    criterion = nn.BCEWithLogitsLoss()
    optimiser = torch.optim.Adam(
        net.parameters(),
        lr=CONFIG["learning-rate"],
        weight_decay=CONFIG["weight-decay"],
    )
    for _ in range(epochs):
        for features, labels in batches:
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
) -> Iterator[Round]:
    """FedAvg over the hospitals for `number` rounds, one Round at a time;
    without `randomness`, without the noise."""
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
