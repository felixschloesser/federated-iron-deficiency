"""Reads the final models the startup keeps on disk, for its data scientist's
pages and for releasing them."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ml.final_model import model_file_paths, read_final_model
from web.startup.training.forms import SubmitRunForm


@dataclass(frozen=True)
class KeptFinalModel:
    """A final model as the startup kept it."""

    run_id: str
    stored_at: datetime
    public_auroc: float
    run_configuration: dict[str, int | float]

    @property
    def run_configuration_items(self) -> list[tuple[str, int | float]]:
        """The parameters the data scientist chose, labelled and ordered as in the
        submit form."""
        return [
            (str(field.label), self.run_configuration[key])
            for name, field in SubmitRunForm.base_fields.items()
            if (key := name.replace("_", "-")) in self.run_configuration
        ]


def final_models(directory: Path) -> list[KeptFinalModel]:
    """Every readable final model the startup kept, newest first."""
    if not directory.is_dir():
        return []
    kept = [
        KeptFinalModel(
            run_id=str(model.run_id),
            stored_at=model.stored_at,
            public_auroc=model.public_auroc,
            run_configuration=model.run_configuration,
        )
        for path in model_file_paths(directory)
        if (model := read_final_model(path)) is not None
    ]
    return sorted(kept, key=lambda model: model.stored_at, reverse=True)
