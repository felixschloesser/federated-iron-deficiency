"""Scenarios: screening models as each hospital stores them
(features/hospital/screening_models.feature); and reading one back."""

from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import torch
from pytest_bdd import given, parsers, scenarios, then, when

from ml.hospital.inference import probability
from ml.hospital.training import dataset_size
from ml.shared.cohort import CBC_VARS, FEATURES
from ml.shared.final_model import Net
from ml.shared.validation import load_data
from tests.conftest import World
from web.hospital.deployment.model_files import (
    ScreeningModel,
    read_screening_model,
    store_fetched,
)

STORED_AT = datetime(2026, 10, 30, 9, 0, tzinfo=UTC)
PUBLIC_AUROC = 0.85
# Files only; declared like every party's scenario module.
pytestmark = pytest.mark.django_db


scenarios("hospital/screening_models.feature")


@pytest.fixture
def cohort() -> pd.DataFrame:
    """A small cohort with both labels, standing in for one hospital's."""
    rng = np.random.default_rng(0)
    frame = pd.DataFrame(rng.normal(size=(200, len(FEATURES))), columns=FEATURES)
    return frame.assign(iron_deficient=rng.integers(0, 2, size=200))


def store(directory: Path, cohort: pd.DataFrame, run_id: int) -> Path:
    torch.manual_seed(run_id)
    return store_fetched(
        directory,
        run_id=run_id,
        state_dict=Net().state_dict(),
        cohort=cohort,
        public_auroc=PUBLIC_AUROC,
        stored_at=STORED_AT,
    )


@given("a training cohort of 200 past patients with both labels")
def hospital(world: World, tmp_path: Path, cohort: pd.DataFrame) -> None:
    world.update(folder=tmp_path, cohort=cohort, error=None)


@given(
    parsers.parse(
        "the disk fills up while the screening model of run {run_id:d} is written"
    )
)
def disk_full(monkeypatch: pytest.MonkeyPatch, run_id: int) -> None:
    def save_half(contents: object, target: Path) -> None:
        Path(target).write_bytes(b"PK half a zip")
        raise OSError("disk full")

    monkeypatch.setattr(torch, "save", save_half)


@when(parsers.re(r"the hospital stores the screening model of run (?P<run_id>\d+)"))
def stores(world: World, run_id: str) -> None:
    try:
        world["path"] = store(world["folder"], world["cohort"], int(run_id))
    except (FileExistsError, OSError) as error:
        world["error"] = error


@then(parsers.re(r'the hospital holds "(?P<name>[^"]+)"$'))
def holds(world: World, name: str) -> None:
    assert world["path"] == world["folder"] / name
    assert [path.name for path in world["folder"].iterdir()] == [name]


@then(
    "it holds the weights, run ID, when it was stored, "
    "the AUROC on public data and the local validation"
)
def holds_metadata(world: World) -> None:
    screening_model = torch.load(world["path"])
    assert set(screening_model) == {
        "state_dict",
        "run_id",
        "stored_at",
        "public_auroc",
        "confusion_matrices",
        "local_auroc",
    }
    assert screening_model["run_id"] == 11
    assert screening_model["stored_at"] == STORED_AT.isoformat()


@then("it holds no threshold")
def holds_no_threshold(world: World) -> None:
    screening_model = torch.load(world["path"])
    assert not any("threshold" in key for key in screening_model)


@then("storing it fails")
def fails(world: World) -> None:
    assert isinstance(world["error"], OSError)
    assert str(world["error"]) == "disk full"


@then(
    "its local validation holds the four counts of its validation and test splits"
    " at each distinct score of the validation split"
)
def local_validation(world: World) -> None:
    matrices = torch.load(world["path"])["confusion_matrices"]
    splits = load_data(world["cohort"])
    rows = {
        "validation": dataset_size(splits.validation),
        "test": dataset_size(splits.test),
    }
    for matrix in matrices.values():
        assert set(matrix) == set(rows)
        for name, size in rows.items():
            assert set(matrix[name]) == {
                "true_positives",
                "false_negatives",
                "false_positives",
                "true_negatives",
            }
            assert sum(matrix[name].values()) == size
    suggested = [
        matrices[threshold]["validation"]["true_positives"]
        + matrices[threshold]["validation"]["false_positives"]
        for threshold in sorted(matrices)
    ]
    # The lowest score is a threshold, so it suggests ferritin for every
    # validation row; each higher score is a threshold where at least one row
    # drops out, so no two thresholds give the same counts.
    assert suggested[0] == rows["validation"]
    assert suggested == sorted(set(suggested), reverse=True)
    assert all(0.0 <= threshold <= 1.0 for threshold in matrices)


@then("an AUROC")
def an_auroc(world: World) -> None:
    assert 0.0 <= torch.load(world["path"])["local_auroc"] <= 1.0


@then("its AUROC on public data is exactly the one the startup sent")
def only_the_startups(world: World) -> None:
    assert torch.load(world["path"])["public_auroc"] == PUBLIC_AUROC


# Reading a stored screening model back, as the hospital's web app does.


def read(path: Path) -> ScreeningModel:
    file = read_screening_model(path.read_bytes())
    assert file is not None
    return file


def test_a_screening_model_screens_like_a_deployment(
    tmp_path: Path, cohort: pd.DataFrame
) -> None:
    file = read(store(tmp_path, cohort, run_id=11))
    cbc = {var: float(cohort[var].iloc[0]) for var in CBC_VARS}
    assert 0.0 <= probability(file.state_dict, cbc, age=30) <= 1.0


def test_a_stored_screening_model_reads_back_whole(
    tmp_path: Path, cohort: pd.DataFrame
) -> None:
    path = store(tmp_path, cohort, run_id=11)
    file = read(path)
    assert file.run_id == "11"
    assert file.stored_at == STORED_AT
    assert file.public_auroc == PUBLIC_AUROC
    assert len(file.local_validation) == len(torch.load(path)["confusion_matrices"])
    assert 0.0 <= file.local_auroc <= 1.0


def test_a_file_that_is_no_model_reads_as_none(tmp_path: Path) -> None:
    assert read_screening_model(b"not a model") is None


def receive(world: World, run_id: int, as_run: int | None = None) -> Path:
    """The weights seeded by run_id, fetched as the screening model of as_run."""
    torch.manual_seed(run_id)
    return store_fetched(
        world["folder"],
        run_id=run_id if as_run is None else as_run,
        state_dict=Net().state_dict(),
        cohort=world["cohort"],
        public_auroc=PUBLIC_AUROC,
        stored_at=STORED_AT,
    )


@given(parsers.parse("the hospital received the screening model of run {run_id:d}"))
def received(world: World, run_id: int) -> None:
    receive(world, run_id)
    world["before"] = (world["folder"] / f"{run_id}.pt").read_bytes()


@when(
    parsers.re(
        r"the hospital receives the screening model of run (?P<run_id>\d+)( again)?"
    )
)
def receives(world: World, run_id: str) -> None:
    try:
        world["path"] = receive(world, int(run_id))
    except OSError as error:
        world["error"] = error


@then("receiving it succeeds")
def receiving_succeeds(world: World) -> None:
    assert world["error"] is None


@when(
    parsers.parse(
        "the hospital receives other weights as the screening model of run {run_id:d}"
    )
)
def receives_other(world: World, run_id: int) -> None:
    try:
        world["path"] = receive(world, run_id + 1000, as_run=run_id)
    except FileExistsError as error:
        world["error"] = error


@then("receiving it is refused")
def receiving_refused(world: World) -> None:
    assert isinstance(world["error"], FileExistsError)
