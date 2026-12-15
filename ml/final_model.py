"""The model's network, and the files and bytes a final model is stored in.

Covers the startup's copy of a final model, the weights sent from the startup to
a hospital, and the helpers the hospital uses to write and read its screening
model files. A file is either read completely or rejected; a partly valid file
is never used."""

import io
import os
import pickle
import tempfile
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import torch
from torch import nn

from ml.cohort import FEATURES


class Net(nn.Module):
    """MLP for binary classification on the NHANES tabular features."""

    def __init__(
        self,
        n_features: int = len(FEATURES),
        h1: int = 64,
        h2: int = 32,
        p_drop: float = 0.2,
    ) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(n_features, h1),
            nn.ReLU(),
            nn.Dropout(p_drop),
            nn.Linear(h1, h2),
            nn.ReLU(),
            nn.Dropout(p_drop),
            nn.Linear(h2, 1),
        )

    def forward(self, features: torch.Tensor) -> torch.Tensor:
        logits: torch.Tensor = self.net(features)
        return logits.squeeze(-1)


# The errors torch.load raises when a file is not a model file, or holds objects
# it refuses to load with weights_only=True.
UNREADABLE_ERRORS = (
    pickle.UnpicklingError,
    RuntimeError,
    EOFError,
    ValueError,
    zipfile.BadZipFile,
)

# The errors reading a field raises when the file lacks it or it holds the wrong
# type.
MISSING_PART_ERRORS = (KeyError, TypeError, ValueError, AttributeError)


@dataclass(frozen=True)
class FinalModel:
    """A final model as the startup keeps it. Every field is required: a file
    missing one is not a final model."""

    state_dict: dict[str, torch.Tensor]
    run_id: int
    stored_at: datetime
    # The AUROC on public data, which no hospital trains on; never one hospital's.
    public_auroc: float
    # The training parameters the run was configured with.
    run_configuration: dict[str, int | float]


def model_file_path(directory: Path, run_id: int | str) -> Path:
    """The path of a training run's final model file, named after its run ID."""
    return directory / f"{run_id}.pt"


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


def model_file_paths(directory: Path) -> list[Path]:
    """The final model files in `directory`: only files named the way
    model_file_path names them; any other file is ignored."""
    return [path for path in directory.glob("*.pt") if path.stem.isdigit()]


def fitting_weights(state_dict: object) -> dict[str, torch.Tensor]:
    """Return the weights if they fit Net(); raise TypeError otherwise."""
    if not isinstance(state_dict, dict):
        raise TypeError("No weights.")
    try:
        Net().load_state_dict(state_dict)
    except RuntimeError as error:
        raise TypeError("The weights do not fit the network.") from error
    return state_dict


def load_contents(data: bytes) -> dict[str, Any] | None:
    """The dict a file's bytes hold, or None if they hold no dict torch can load
    safely."""
    try:
        # weights_only=True: never unpickle arbitrary objects, because the bytes
        # come from another party.
        contents = torch.load(io.BytesIO(data), weights_only=True)
    except UNREADABLE_ERRORS:
        return None
    return contents if isinstance(contents, dict) else None


def write_contents(path: Path, contents: dict[str, Any]) -> None:
    """Write `contents` to `path`; fail if a file already exists there, or if
    its folder does not exist. The folder's owner creates it, never a writer,
    so a wrong path fails instead of keeping a file where no reader looks."""
    if path.exists():
        raise FileExistsError(path)
    # Write to a temporary file in the same folder, then hard-link it to its
    # final name. A reader never sees half a file, the "*.pt" glob never matches
    # the temporary one, and if two writers race, the second fails because a
    # link never replaces an existing file.
    descriptor, name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".partial"
    )
    os.close(descriptor)
    partial = Path(name)
    try:
        torch.save(contents, partial)
        os.link(partial, path)
    finally:
        partial.unlink(missing_ok=True)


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


def read_final_model(path: Path) -> FinalModel | None:
    """Read the startup's copy of a final model. None if the file is unreadable,
    lacks a field, or its weights do not fit the network."""
    contents = load_contents(path.read_bytes())
    if contents is None:
        return None
    try:
        return FinalModel(
            state_dict=fitting_weights(contents["state_dict"]),
            run_id=int(contents["run_id"]),
            stored_at=datetime.fromisoformat(contents["stored_at"]),
            public_auroc=float(contents["public_auroc"]),
            run_configuration=dict(contents["run_configuration"]),
        )
    except MISSING_PART_ERRORS:
        return None


def weights_to_bytes(state_dict: dict[str, torch.Tensor]) -> bytes:
    """Serialize a final model's weights to send to a hospital."""
    buffer = io.BytesIO()
    torch.save(state_dict, buffer)
    return buffer.getvalue()


def weights_from_bytes(data: bytes) -> dict[str, torch.Tensor] | None:
    """Deserialize weights received from the startup; None if they are unreadable
    or do not fit the network."""
    contents = load_contents(data)
    try:
        return None if contents is None else fitting_weights(contents)
    except MISSING_PART_ERRORS:
        return None
