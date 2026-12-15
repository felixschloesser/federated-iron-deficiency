"""The startup's keeping of final models: the folder they are written to, the
file each run's final model is stored in, and the marker a run leaves when no
hospital trained.

The ServerApp writes them and the startup's web app reads them, as they share
no other channel. The file format itself is in ml.shared.final_model, which the
hospital's screening models use too."""

import os
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

import torch

from ml.shared.final_model import model_file_path, write_contents

# Why a run has no final model; the startup's run list shows it as the run's details.
NO_HOSPITAL_TRAINED = "no hospital trained: no final model kept"


def no_model_marker_path(directory: Path, run_id: int | str) -> Path:
    """The path of the marker a run leaves when no hospital trained: a file
    beside the final models, which the ServerApp writes and the startup's web
    app reads, as they share no other channel."""
    return directory / f"{run_id}.untrained"


def no_final_model_reason(directory: Path, run_id: int | str) -> str | None:
    """Why the run has no final model, or None if it left no marker."""
    marker = no_model_marker_path(directory, run_id)
    return NO_HOSPITAL_TRAINED if marker.exists() else None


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


def write_final_model(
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
    validation. An existing file is never overwritten."""
    path = model_file_path(directory, run_id)
    write_contents(
        path,
        {
            "state_dict": state_dict,
            "run_id": run_id,
            "stored_at": stored_at.isoformat(),
            "public_auroc": public_auroc,
            "run_configuration": run_configuration,
        },
    )
    return path
