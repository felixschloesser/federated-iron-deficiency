"""Local training at each hospital: differential privacy per record, and the
ledger that charges each run against its patients' budget."""

import functools
import os
import warnings
from collections.abc import Sized
from pathlib import Path

import pandas as pd
import torch
from opacus import PrivacyEngine
from opacus.accountants import RDPAccountant
from torch import nn

from ml.hospital.training_cohort import (
    RUN_BUDGET,
    RUNS_PER_PATIENT,
    ledger_locked,
    record_round,
    record_spent,
    rounds_trained,
    runs_charged,
)
from ml.shared.cohort import row_keys
from ml.shared.validation import Loader

# Differential privacy per record (DP-SGD): each record's gradient is clipped to
# this norm, and each batch's sum gets Gaussian noise of a multiple of it. The
# multiple is not run configuration: the startup, whom the noise is against,
# writes the run configuration. Each hospital derives it from the run as
# configured and its own cohort's batches, so that the run spends RUN_BUDGET.
MAX_GRADIENT_NORM = 1.0
DELTA = 1e-5
# How far below RUN_BUDGET the derived noise may leave a run's epsilon.
TOLERANCE = 0.01
# PyTorch's generator: its state as bytes, where the 624 words of the Mersenne
# Twister lie in it, and how many bytes each takes (the word itself is 4).
STATE_BYTES = 5056
FIRST_WORD = 24
WORDS = 624
WORD_BYTES = 8


class OverBudget(RuntimeError):
    """Raised when a run asks for more than the hospital trains: a round beyond
    those it stated, or a run beyond those its privacy budget allows."""


def budget(noise: float, batches: int, steps: int) -> float:
    """The epsilon that `steps` noisy steps spend on a training split of
    `batches` batches: Opacus draws each record into a batch with probability
    one over the number of batches."""
    accountant = RDPAccountant()
    for _ in range(steps):
        accountant.step(noise_multiplier=noise, sample_rate=1 / batches)
    return accountant.get_epsilon(DELTA)


@functools.cache
def noise_for(batches: int, steps: int) -> float:
    """The noise multiplier at which `steps` noisy steps over `batches` batches
    spend RUN_BUDGET: never above it, and at most TOLERANCE below. The fewer
    the batches or the more the steps, the more noise. Found by doubling, then
    halving the interval, with the same accountant as budget()."""
    below, noise = 0.0, 1.0
    while budget(noise, batches, steps) > RUN_BUDGET:
        below, noise = noise, 2 * noise
    while budget(noise, batches, steps) < RUN_BUDGET - TOLERANCE:
        middle = (below + noise) / 2
        if budget(middle, batches, steps) > RUN_BUDGET:
            below = middle
        else:
            noise = middle
    return noise


def require_batches(batches: int) -> None:
    """Refuse a training split smaller than one batch, which has nothing to draw
    records by."""
    if batches == 0:
        raise OverBudget(
            "The training split holds fewer records than one of the run's batches."
        )


def run_noise(*, batches: int, epochs: int, rounds: int, trained: int) -> float:
    """The noise this hospital trains a round of a run with: that at which the
    run as stated spends RUN_BUDGET on this cohort. The startup writes the run
    configuration, so more rounds, more local epochs or larger batches get more
    noise, and no round beyond those the run states trains. `trained` is how
    many rounds of the run this hospital has trained.

    The accounting takes the training split's size, and so its batches, as a
    public input: every update states it (num-examples), so the guarantee is
    given that size and says nothing about it. The noise follows from these
    four numbers and from nothing else about the cohort."""
    require_batches(batches)
    if trained >= rounds:
        raise OverBudget(
            f"The run stated {rounds} rounds, and this hospital has trained {trained}."
        )
    return noise_for(batches, rounds * epochs * batches)


def charge(directory: Path, run_id: int, rows: pd.DataFrame, rounds: int) -> int:
    """Charge a round of run `run_id` on the training cohort `rows` to the ledger
    in `directory`, and return how many rounds of the run had trained here
    before it. One hold of the ledger covers the whole decision, so the ledger
    is the only state it rests on: nothing a hospital provided earlier is
    trusted.

    Refused, charging nothing, if the run has trained its `rounds` already, or
    if a lab record in `rows` has trained in RUNS_PER_PATIENT other runs. A
    lab record the run charged in an earlier round does not count again, so
    later rounds, and a cohort provided again after an opt-out, which finds the
    same keys, cannot reset what a lab record has spent: two runs on two
    cohorts that differ by one patient could single her out."""
    keys = set(row_keys(rows))
    # Held from the read to the write, so two ClientApps cannot both see the
    # last run free.
    with ledger_locked(directory):
        trained = rounds_trained(directory, run_id)
        if trained >= rounds:
            raise OverBudget(
                f"The run stated {rounds} rounds, and this hospital has trained"
                f" {trained}."
            )
        charged = runs_charged(directory)
        if any(
            run_id not in charged.get(key, set())
            and len(charged.get(key, set())) >= RUNS_PER_PATIENT
            for key in keys
        ):
            raise OverBudget(
                f"A lab record in the training cohort has been charged the"
                f" {RUNS_PER_PATIENT} runs its lab records allow: each lab record"
                f" trains in {RUNS_PER_PATIENT} runs at most, each spending an"
                f" epsilon of {RUN_BUDGET:.2f} of its privacy budget."
            )
        record_spent(
            directory,
            run_id,
            RUN_BUDGET,
            sorted(key for key in keys if run_id not in charged.get(key, set())),
        )
        record_round(directory, run_id)
        return trained


def hospital_randomness() -> torch.Generator:
    """A generator for a hospital's batches and noise, its whole state drawn
    from the operating system. Seeding it would not do: PyTorch keeps 32 bits
    of a seed, few enough to try them all, and whoever finds the seed can take
    the noise off again. It is still no cryptographic generator: enough of its
    raw output gives its state away."""
    generator = torch.Generator()
    state = bytearray(generator.get_state().numpy().tobytes())
    if len(state) != STATE_BYTES:
        raise RuntimeError("PyTorch's generator no longer keeps its state this way.")
    for word in range(WORDS):
        at = FIRST_WORD + word * WORD_BYTES
        state[at : at + 4] = os.urandom(4)
    generator.set_state(torch.frombuffer(state, dtype=torch.uint8).clone())
    return generator


def train(
    net: nn.Module,
    trainloader: Loader,
    randomness: torch.Generator,
    noise: float,
    epochs: int = 1,
    lr: float = 1e-3,
    weight_decay: float = 1e-4,
) -> None:
    """Train for ``epochs`` epochs so that the weights tell little about any one
    record: every batch is drawn at random, each record's gradient is clipped
    and the batch's sum gets `noise` times the clipping norm (run_noise). The
    draws and the noise come from `randomness`, which the hospital seeds
    itself: whoever knew its seed could take the noise off again, so it never
    follows the run's seed."""
    if len(trainloader) == 0:
        # A batch is the unit of the random draws, so a split smaller than one
        # leaves nothing to draw them by.
        raise ValueError(
            f"The training split holds {dataset_size(trainloader)} records, fewer"
            f" than one batch of {trainloader.batch_size}."
        )
    net.train()
    criterion = nn.BCEWithLogitsLoss()
    optimiser = torch.optim.Adam(net.parameters(), lr=lr, weight_decay=weight_decay)
    # Opacus draws the batches with the loader's generator.
    trainloader.generator = randomness
    with warnings.catch_warnings():
        # The one warning this repository silences (.claude/CLAUDE.md, Gates):
        # the cryptographic generator Opacus asks for, torchcsprng, has no build
        # for Python 3.13, so the noise comes from PyTorch's own generator.
        warnings.filterwarnings("ignore", message="Secure RNG turned off")
        engine = PrivacyEngine()
    # "ew": PyTorch's expanded weights compute each record's gradient; Opacus's
    # default hooks make PyTorch warn on a network whose input needs no gradient.
    private_net, private_optimiser, batches = engine.make_private(
        module=net,
        optimizer=optimiser,
        data_loader=trainloader,
        noise_multiplier=noise,
        max_grad_norm=MAX_GRADIENT_NORM,
        noise_generator=randomness,
        grad_sample_mode="ew",
    )

    for _ in range(epochs):
        for features, labels in batches:
            if len(labels) == 0:  # A random draw can come up empty.
                continue
            private_optimiser.zero_grad()
            criterion(private_net(features), labels).backward()
            private_optimiser.step()


def dataset_size(loader: Loader) -> int:
    """Return the number of rows in a loader's dataset."""
    if not isinstance(loader.dataset, Sized):
        raise TypeError("The loader's dataset has no length")
    return len(loader.dataset)
