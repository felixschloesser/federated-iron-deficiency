"""Reads the final models the startup keeps on disk, for its data scientist's
pages and for releasing them."""

from pathlib import Path

from ml.shared.final_model import FinalModel, model_file_paths, read_final_model


def final_models(directory: Path) -> list[FinalModel]:
    """Every readable final model the startup kept, newest first."""
    if not directory.is_dir():
        return []
    kept = [
        model
        for path in model_file_paths(directory)
        if (model := read_final_model(path)) is not None
    ]
    return sorted(kept, key=lambda model: model.stored_at, reverse=True)
