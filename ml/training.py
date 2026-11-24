"""Local training at each hospital, and storing the final model at the startup:
one file per training run, which recipient hospitals can fetch once it is
released."""

import os
import warnings
from collections.abc import Mapping, Sized
from datetime import datetime
from pathlib import Path

import torch
from opacus import PrivacyEngine
from torch import nn

from ml.final_model import FinalModel, model_file_path, write_final_model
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
