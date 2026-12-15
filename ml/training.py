"""Local training at each hospital, and storing the final model at the startup:
one file per training run, which recipient hospitals can fetch once it is
released."""

import fcntl
import functools
import os
import warnings
from collections.abc import Mapping, Sized
from datetime import datetime
from pathlib import Path

import torch
from opacus import PrivacyEngine
from opacus.accountants import RDPAccountant
from torch import nn

from ml.final_model import FinalModel, model_file_path, write_final_model
from ml.training_cohort import (
    RUN_BUDGET,
    RUNS_PER_PATIENT,
    record_spent,
    runs_charged,
)
from ml.validation import Loader

# Differential privacy per record (DP-SGD): each record's gradient is clipped to
# this norm, and each batch's sum gets Gaussian noise of a multiple of it. The
# multiple is not run configuration: the startup, whom the noise is against,
# writes the run configuration. Each hospital derives it from the run as
# configured and its own cohort's batches, so that the run spends RUN_BUDGET.
MAX_GRADIENT_NORM = 1.0
# The file in the ledger's folder that serialises charges across processes.
LOCK_FILE = "lock"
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


def run_noise(*, batches: int, epochs: int, rounds: int, trained: int) -> float:
    """The noise this hospital trains a round of a run with: that at which the
    run as stated spends RUN_BUDGET on this cohort. The startup writes the run
    configuration, so more rounds, more local epochs or larger batches get more
    noise, and no round beyond those the run states trains. `trained` is how
    many rounds of the run this hospital has trained."""
    if batches == 0:
        raise OverBudget(
            "The training split holds fewer records than one of the run's batches."
        )
    if trained >= rounds:
        raise OverBudget(
            f"The run stated {rounds} rounds, and this hospital has trained {trained}."
        )
    return noise_for(batches, rounds * epochs * batches)


def charge(directory: Path, run_id: int, cohort: str, runs: int) -> None:
    """Charge a run's RUN_BUDGET to the training cohort of SHA-256 `cohort`, in
    the ledger in `directory`, before any of its rounds trains; refuse the run
    if the cohort has been charged the `runs` its lab records allow. Called
    before every round: a run already in the ledger paid in its first, so its
    later rounds do not count again, and a run cannot train a round unrecorded.

    The budget is each lab record's: the hospital leaves out of a training
    cohort the records that have trained in RUNS_PER_PATIENT runs, and tells
    the cohort how many runs its records still allow. Providing the cohort
    again, as after an opt-out, does not reset that, or two runs on two cohorts
    that differ by one patient could single her out."""
    # Held from the read to the write, so two ClientApps cannot both see the
    # last run free. flock is POSIX only; the project runs on macOS and Linux.
    with (directory / LOCK_FILE).open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        charged = runs_charged(directory)
        if any(run_id in run_ids for run_ids in charged.values()):
            return
        if len(charged.get(cohort, ())) >= runs:
            raise OverBudget(
                f"The training cohort has been charged the {runs} runs its lab"
                f" records allow: each lab record trains in {RUNS_PER_PATIENT} runs"
                f" at most, each spending an epsilon of {RUN_BUDGET:.2f} of its"
                " privacy budget."
            )
        record_spent(directory, run_id, RUN_BUDGET, cohort)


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


# The run configuration keys that say how a model was trained.
TRAINING_PARAMETERS = (
    "num-server-rounds",
    "local-epochs",
    "learning-rate",
    "weight-decay",
    "batch-size",
    "model-seed",
)


class FinalModelsFolderUnavailable(RuntimeError):
    """The ServerApp has no folder it can keep the final model in."""


def startup_final_models(environ: Mapping[str, str]) -> Path | None:
    """The startup's folder of final models: the absolute path FINAL_MODELS_DIR
    names, which the deployment creates and the ServerApp writes to. None if the
    deployment names none, as on SuperGrid, where Flower runs the ServerApp and
    the startup could not read a kept model anyway.

    Checked before training, so a run whose final model could not be kept never
    starts. The ServerApp never creates the folder, so a wrong path cannot
    quietly keep final models where the startup's web app does not look."""
    named = environ.get("FINAL_MODELS_DIR", "")
    if not named:
        return None
    folder = Path(named)
    if not (folder.is_absolute() and folder.is_dir() and os.access(folder, os.W_OK)):
        raise FinalModelsFolderUnavailable(
            f"FINAL_MODELS_DIR={named} is not an absolute path to a folder the"
            " ServerApp can write to."
        )
    return folder


def training_parameters(run_config: Mapping[str, object]) -> dict[str, int | float]:
    """Only the training parameters of a run configuration."""
    return {
        key: value
        for key, value in run_config.items()
        if key in TRAINING_PARAMETERS and isinstance(value, (int, float))
    }


def keep_final_model(
    directory: Path,
    *,
    run_id: int,
    state_dict: dict[str, torch.Tensor],
    public_auroc: float,
    stored_at: datetime,
    run_configuration: dict[str, int | float],
) -> Path:
    """Store the startup's copy of a training run's final model: the weights
    every hospital was sent, without any hospital's standardization or local
    validation."""
    path = model_file_path(directory, run_id)
    write_final_model(
        path,
        FinalModel(
            state_dict=state_dict,
            run_id=run_id,
            stored_at=stored_at,
            public_auroc=public_auroc,
            run_configuration=run_configuration,
        ),
    )
    return path
