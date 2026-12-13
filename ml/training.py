"""Local training at each hospital, and storing the final model at the startup:
one file per training run, which recipient hospitals can fetch once it is
released."""

import math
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
from ml.training_cohort import LIFETIME_BUDGET, budget_spent, record_spent
from ml.validation import Loader

# Differential privacy per record (DP-SGD): each record's gradient is clipped to
# this norm, and each batch's sum gets Gaussian noise of NOISE_MULTIPLIER times
# it. Constants, not run configuration: the startup, whom the noise is against,
# writes the run configuration. 1.0 is the most noise at which no hospital does
# worse by federating than by training alone (tests/ml/test_against_training_alone.py);
# one run at the default configuration then spends an epsilon of 4 to 8 per
# hospital (analysis/noise.py).
MAX_GRADIENT_NORM = 1.0
NOISE_MULTIPLIER = 1.0
# What a run may spend of a cohort's privacy budget stays below this epsilon, at
# DELTA. An epsilon lets an attacker's odds that a record is in the cohort grow
# e^epsilon-fold at most; at ln 1000 a test that wrongly flags 1 record in 1,000
# may catch every member, so beyond it the guarantee no longer limits the
# attacker Carlini et al. (2022) measure by. The 1 in 1,000 is a choice.
BUDGET_BELOW = math.log(1000)
# What all runs at a hospital may spend together stays below
# ml.training_cohort.LIFETIME_BUDGET, kept there so the hospital's web app,
# which may not import this module, can show it.
DELTA = 1e-5
# PyTorch's generator: its state as bytes, where the 624 words of the Mersenne
# Twister lie in it, and how many bytes each takes (the word itself is 4).
STATE_BYTES = 5056
FIRST_WORD = 24
WORDS = 624
WORD_BYTES = 8


class OverBudget(RuntimeError):
    """Raised when training would spend more of a cohort's privacy budget than
    a run may, or more of the hospital's than all its runs may together."""


def budget(noise: float, batches: int, steps: int) -> float:
    """The epsilon that `steps` noisy steps spend on a training split of
    `batches` batches: Opacus draws each record into a batch with probability
    one over the number of batches."""
    accountant = RDPAccountant()
    for _ in range(steps):
        accountant.step(noise_multiplier=noise, sample_rate=1 / batches)
    return accountant.get_epsilon(DELTA)


def within_budget(*, batches: int, epochs: int, rounds: int, trained: int) -> float:
    """Refuse a round of a run that would spend too much on this cohort, and
    return the epsilon the run as stated spends. The startup writes the run
    configuration, and more rounds, more local epochs or larger batches all
    spend more: so the hospital's side counts what the run as stated would
    spend, and trains no round beyond those it states. `trained` is how many
    rounds of the run this hospital has trained."""
    if batches == 0:
        # train() refuses a split smaller than one batch, and says why; the
        # run's cohort cannot change, so none of its rounds trains.
        return 0.0
    spends = budget(NOISE_MULTIPLIER, batches, rounds * epochs * batches)
    if spends >= BUDGET_BELOW:
        raise OverBudget(
            f"A run of {rounds} rounds of {epochs} local epochs in {batches}"
            f" batches would spend an epsilon of {spends:.1f} on this training"
            f" cohort; a run may spend less than {BUDGET_BELOW:.1f}."
        )
    if trained >= rounds:
        raise OverBudget(
            f"The run stated {rounds} rounds, and this hospital has trained {trained}."
        )
    return spends


def charge(directory: Path, run_id: int, spends: float) -> None:
    """Charge a run's stated epsilon to the hospital's privacy budget, whose
    ledger is in `directory`, before any of its rounds trains; refuse the run
    if all runs together would spend LIFETIME_BUDGET or more. Called before
    every round: a run already in the ledger paid in its first, so its later
    rounds do not count again, and a run cannot train a round unrecorded.

    The total is the hospital's, not a training cohort's: providing the cohort
    again, as after an opt-out, does not reset it, or two runs on two cohorts
    that differ by one patient could single her out. A cohort of entirely new
    patients still counts against the same total: a simplification."""
    spent = budget_spent(directory)
    if run_id in spent:
        return
    total = sum(spent.values())
    if total + spends >= LIFETIME_BUDGET:
        raise OverBudget(
            f"The run would spend an epsilon of {spends:.1f}, and this hospital's"
            f" runs have spent {total:.1f} of its privacy budget; together they"
            f" may spend less than {LIFETIME_BUDGET:.0f}."
        )
    record_spent(directory, run_id, spends)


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
    epochs: int = 1,
    lr: float = 1e-3,
    weight_decay: float = 1e-4,
) -> None:
    """Train for ``epochs`` epochs so that the weights tell little about any one
    record: every batch is drawn at random, each record's gradient is clipped
    and the batch's sum gets noise. The draws and the noise come from
    `randomness`, which the hospital seeds itself: whoever knew its seed could
    take the noise off again, so it never follows the run's seed."""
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
        noise_multiplier=NOISE_MULTIPLIER,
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


# The run configuration keys that say how a model was trained. The run
# configuration also carries the W&B key, which is left out.
TRAINING_PARAMETERS = (
    "num-server-rounds",
    "fraction-evaluate",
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
    federated_auroc: float,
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
            federated_auroc=federated_auroc,
            run_configuration=run_configuration,
        ),
    )
    return path
