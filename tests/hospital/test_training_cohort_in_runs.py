"""Scenarios: a training run trains on one training cohort per hospital
(features/training_cohort_in_runs.feature), through the reader the ClientApp's
load_cohort calls; a run's state is the SHA-256 it noted, as load_cohort keeps
it in Flower's context.state from round to round. Flower itself is not
imported here: it warns on import (click 8.3), and the containers run it."""

import math
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from django.core.exceptions import ValidationError
from pytest_bdd import given, parsers, scenarios, then, when

from ml.shared.cohort import FEATURES
from ml.shared.validation import row_keys
from tests.conftest import World
from tests.hospital.conftest import (
    found_cohort,
    make_lab_records,
    make_laboratory_director,
)

NOW = datetime(2026, 11, 6, 9, 0, tzinfo=UTC)
pytestmark = pytest.mark.django_db
# The rounds the runs of these scenarios state.
ROUNDS = 3

CONFIG = tomllib.loads(Path("pyproject.toml").read_text())["tool"]["flwr"]["app"][
    "config"
]

scenarios("training_cohort_in_runs.feature")


@pytest.fixture(autouse=True)
def clock(world: World) -> None:
    """The time this module's shared steps (tests/hospital/conftest.py) record."""
    world["now"] = NOW


@given("a hospital whose laboratory director provided the training cohort")
def provided(world: World, db: None, cohort_dir: Path) -> None:
    from web.hospital.cohort.models import TrainingCohort

    world["director"] = make_laboratory_director("Director One")
    make_lab_records(520, iron_deficient=20)
    TrainingCohort.objects.provide(directory=cohort_dir, by=world["director"], now=NOW)
    first = found_cohort(cohort_dir)
    assert first is not None
    world["first_keys"] = row_keys(first)


def read(world: World, cohort_dir: Path) -> None:
    from ml.hospital.training_cohort import (
        TrainingCohortUnavailable,
        read_training_cohort,
    )

    try:
        world["noted"], world["rows"] = read_training_cohort(
            cohort_dir, world.get("noted")
        )
    except TrainingCohortUnavailable as error:
        world["error"] = error


@when(
    "the startup's code at the hospital reads the training cohort in a run's first"
    " round"
)
@given(
    "the startup's code at the hospital read the training cohort in a run's first round"
)
def first_round(world: World, cohort_dir: Path) -> None:
    world.pop("noted", None)
    read(world, cohort_dir)


@when(
    "the startup's code at the hospital reads the training cohort in another run's"
    " first round"
)
def another_run(world: World, cohort_dir: Path) -> None:
    # A new run starts with nothing noted.
    world.pop("noted", None)
    read(world, cohort_dir)


@when("it reads the training cohort in the run's next round")
def next_round(world: World, cohort_dir: Path) -> None:
    world.pop("rows", None)
    read(world, cohort_dir)


@given("the laboratory director withdrew the training cohort")
def withdrew(world: World, cohort_dir: Path) -> None:
    from web.hospital.cohort.models import TrainingCohort

    TrainingCohort.objects.withdraw(directory=cohort_dir, by=world["director"], now=NOW)


@given(
    "the laboratory director provided a new training cohort after new lab records"
    " arrived"
)
def provided_new(world: World, cohort_dir: Path) -> None:
    from web.hospital.cohort.models import TrainingCohort

    make_lab_records(5)
    TrainingCohort.objects.provide(directory=cohort_dir, by=world["director"], now=NOW)


@when(
    parsers.parse(
        "a run of {rounds:d} rounds of {epochs:d} local epochs trains on a training"
        " cohort of {size:d} past patients"
    )
)
def run_on(world: World, rounds: int, epochs: int, size: int) -> None:
    """What the ClientApp derives before a round trains: the noise of a run as
    configured, on this cohort's batches."""
    from ml.hospital.training import run_noise
    from ml.shared.validation import load_data

    rows = pd.DataFrame(
        {var: [float(row % 7) for row in range(size)] for var in FEATURES}
        | {"iron_deficient": [row % 2 for row in range(size)]}
    )
    batches = len(load_data(rows, CONFIG["batch-size"]).train)
    noise = run_noise(batches=batches, epochs=epochs, rounds=rounds, trained=0)
    world.setdefault("runs", []).append((noise, batches, rounds * epochs * batches))


@then("the run spends an epsilon of ln 10 / 2, at most 0.01 below it")
def spends_half(world: World) -> None:
    from ml.hospital.training import budget

    ((noise, batches, steps),) = world["runs"]
    assert math.log(10) / 2 - 0.01 <= budget(noise, batches, steps) <= math.log(10) / 2


@then(parsers.parse("the first run's noise is {comparison} than the second's"))
def compared(world: World, comparison: str) -> None:
    (first, *_), (second, *_) = world["runs"]
    assert first > second if comparison == "larger" else first < second


@when(parsers.parse('run "{run_id:d}" trains its {which} round at the hospital'))
@given(parsers.parse('run "{run_id:d}" trained its {which} round at the hospital'))
def charged(world: World, cohort_dir: Path, run_id: int) -> None:
    """What the ClientApp does before a round trains: read the training cohort
    and charge the run to the ledger beside it. The round is the same call
    whichever it is: the ledger, keyed by run ID, tells them apart."""
    from ml.hospital.training import OverBudget, charge
    from ml.hospital.training_cohort import budget_directory, read_training_cohort

    _, rows = read_training_cohort(cohort_dir, None)
    try:
        charge(budget_directory(cohort_dir), run_id, rows, ROUNDS)
    except OverBudget as error:
        world["refused"] = error


@when(
    parsers.parse(
        'runs "{first:d}" and "{second:d}" train their first rounds at the hospital'
        " at once"
    )
)
def charged_at_once(
    world: World,
    cohort_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    first: int,
    second: int,
) -> None:
    """Two ClientApps charge at the same moment, each pausing between its check
    and its write, as a slow disk would make them: a charge not held against the
    other lets both pass the check."""
    import time
    from concurrent.futures import ThreadPoolExecutor

    from ml.hospital.training import OverBudget, charge
    from ml.hospital.training_cohort import (
        budget_directory,
        read_training_cohort,
        record_spent,
    )

    def slow_record_spent(*args: Any) -> None:
        time.sleep(0.2)
        record_spent(*args)

    monkeypatch.setattr("ml.hospital.training.record_spent", slow_record_spent)
    _, rows = read_training_cohort(cohort_dir, None)

    def attempt(run_id: int) -> OverBudget | None:
        try:
            charge(budget_directory(cohort_dir), run_id, rows, ROUNDS)
        except OverBudget as error:
            return error
        return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, [first, second]))
    world["refusals"] = [error for error in outcomes if error is not None]


@then(parsers.parse('exactly one of them is refused, naming "{reason}"'))
def one_refused(world: World, reason: str) -> None:
    (error,) = world["refusals"]
    assert reason in str(error)


@then(parsers.parse('training is refused, naming "{reason}"'))
def refused(world: World, reason: str) -> None:
    assert reason in str(world["refused"])


def runs_of(cohort_dir: Path, keys: list[str]) -> list[int]:
    """How many runs the ledger has charged to each lab record of `keys`."""
    from ml.hospital.training_cohort import budget_directory, runs_charged

    charged = runs_charged(budget_directory(cohort_dir))
    return [len(charged.get(key, ())) for key in keys]


@then(
    parsers.re(
        r"the training cohort's most charged lab record has been charged"
        r" (?P<count>\d+) runs?$"
    )
)
def charged_runs(cohort_dir: Path, count: str) -> None:
    held = found_cohort(cohort_dir)
    assert held is not None
    assert max(runs_of(cohort_dir, row_keys(held))) == int(count)


@then(
    parsers.re(
        r"the lab records of the first training cohort have been charged"
        r" (?P<count>\d+) runs?$"
    )
)
def first_charged(world: World, cohort_dir: Path, count: str) -> None:
    assert set(runs_of(cohort_dir, world["first_keys"])) == {int(count)}


@then(
    parsers.re(
        r"the lab records only the second training cohort holds have been charged"
        r" (?P<count>\d+) runs?$"
    )
)
def second_charged(world: World, cohort_dir: Path, count: str) -> None:
    held = found_cohort(cohort_dir)
    assert held is not None
    only_second = [key for key in row_keys(held) if key not in world["first_keys"]]
    assert only_second
    assert set(runs_of(cohort_dir, only_second)) == {int(count)}


@given(
    "a training cohort holding a lab record that trained in two runs is in the folder"
)
def spent_record_in_folder(world: World, cohort_dir: Path) -> None:
    """A cohort of a new SHA-256 that keeps one spent record, as one the director
    did not filter would be."""
    from ml.hospital.training_cohort import write_training_cohort

    held = found_cohort(cohort_dir)
    assert held is not None
    fresh = held.iloc[:5].copy()
    fresh[FEATURES] = fresh[FEATURES] + 1000.0
    world["spent_keys"] = row_keys(fresh)
    write_training_cohort(pd.concat([held.iloc[:1], fresh]), cohort_dir)


@then(parsers.parse('run "{run_id:d}" has charged no lab record'))
def charged_none(world: World, cohort_dir: Path, run_id: int) -> None:
    from ml.hospital.training_cohort import budget_directory, runs_charged

    charged = runs_charged(budget_directory(cohort_dir))
    assert not [key for key, runs in charged.items() if run_id in runs]


@given(
    parsers.parse(
        'run "{run_id:d}" trained {count:d} rounds of {rounds:d} stated at the hospital'
    )
)
def trained_rounds(
    world: World, cohort_dir: Path, run_id: int, count: int, rounds: int
) -> None:
    from ml.hospital.training import charge
    from ml.hospital.training_cohort import budget_directory, read_training_cohort

    _, rows = read_training_cohort(cohort_dir, None)
    world["stated"] = rounds
    for _ in range(count):
        charge(budget_directory(cohort_dir), run_id, rows, rounds)


@when(parsers.parse('run "{run_id:d}" trains a round after a restart'))
def restarted_round(world: World, cohort_dir: Path, run_id: int) -> None:
    """A fresh ClientApp call: Flower's state is empty, the count only in the
    ledger's folder."""
    from ml.hospital.training import OverBudget, charge
    from ml.hospital.training_cohort import budget_directory, read_training_cohort

    _, rows = read_training_cohort(cohort_dir, None)
    try:
        world["before"] = charge(
            budget_directory(cohort_dir), run_id, rows, world["stated"]
        )
    except OverBudget as error:
        world["refused"] = error


@then(parsers.parse("the run had trained {count:d} rounds before it"))
def trained_before(world: World, count: int) -> None:
    assert world["before"] == count


@given(
    parsers.parse(
        "lab records of {count:d} more eligible past patients arrived, {deficient:d}"
        " of them iron deficient"
    )
)
def more_records(count: int, deficient: int) -> None:
    make_lab_records(count, iron_deficient=deficient)


@when("the laboratory director tries to provide the training cohort")
def tries_to_provide(world: World, cohort_dir: Path) -> None:
    from web.hospital.cohort.models import TrainingCohort

    try:
        TrainingCohort.objects.provide(
            directory=cohort_dir, by=world["director"], now=NOW
        )
    except ValidationError as error:
        world["error"] = error


@then(parsers.parse('the refusal says "{words}"'))
def refusal_says(world: World, words: str) -> None:
    assert words in str(world["error"].message)


@then(parsers.parse("the training cohort holds {count:d} past patients"))
def holds(count: int) -> None:
    from web.hospital.cohort.models import TrainingCohort

    provided = TrainingCohort.objects.provided()
    assert provided is not None
    assert provided.past_patients == count


@then(
    parsers.parse(
        "providing leaves out {count:d} past patients whose lab records trained in"
        " two runs"
    )
)
def leaves_out(cohort_dir: Path, count: int) -> None:
    from web.hospital.cohort.models import LabRecord, TrainingCohort

    exhausted = TrainingCohort.objects.exhausted(cohort_dir)
    assert LabRecord.objects.summary(exhausted).exhausted == count


@then("it reads the provided training cohort's rows")
def reads_provided(world: World) -> None:
    from web.hospital.cohort.models import TrainingCohort

    provided = TrainingCohort.objects.provided()
    assert provided is not None
    assert "error" not in world, world.get("error")
    rows = world["rows"]
    assert list(rows.columns) == [*FEATURES, "iron_deficient"]
    assert len(rows) == provided.past_patients
    assert int(rows["iron_deficient"].sum()) == provided.iron_deficient
    assert world["noted"] == provided.sha256


@then(parsers.parse('reading fails, naming "{reason}"'))
def fails(world: World, reason: str) -> None:
    assert "rows" not in world
    assert reason in str(world["error"])


@when("the practice opts out the sample of a past patient in the training cohort")
def opts_out_held(world: World) -> None:
    from web.hospital.cohort.models import TrainingCohort
    from web.hospital.lab.models import Sample

    provided = TrainingCohort.objects.provided()
    assert provided is not None
    record = provided.lab_records.select_related("sample__practice").first()
    assert record is not None
    Sample.objects.opt_out(
        practice=record.sample.practice, sample_id=record.sample.sample_id
    )


@when("the practice opts out the sample of a past patient left out as spent")
def opts_out_spent() -> None:
    from web.hospital.cohort.models import LabRecord, TrainingCohort
    from web.hospital.lab.models import Sample

    provided = TrainingCohort.objects.provided()
    assert provided is not None
    record = (
        LabRecord.objects.exclude(pk__in=provided.lab_records.all())
        .select_related("sample__practice")
        .eligible()
        .first()
    )
    assert record is not None
    Sample.objects.opt_out(
        practice=record.sample.practice, sample_id=record.sample.sample_id
    )
