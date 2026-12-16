"""The hospital's builders: its staff, the practices it knows, the lab orders
its endpoint records, its analyser stand-in, and screening models as they arrive."""

from typing import TYPE_CHECKING

import pytest
from django.core.exceptions import ValidationError
from pytest_bdd import given, parsers, then, when

from ml.shared.cohort import FEATURES
from tests.conftest import World, make_user
from tests.django_settings import use_test_settings
from web.shared.vocabulary import Gender

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    import pandas as pd

    from web.hospital.analyser.models import Participant
    from web.hospital.lab.models import Practice, TestRequest
    from web.shared.accounts.models import User
    from web.shared.vocabulary import Test

# The settings every test of this party runs with (tests/django_settings.py).
__all__ = ["use_test_settings"]


def make_laboratory_staff_member(name: str) -> "User":
    from web.shared.accounts.roles import Role

    return make_user(name, Role.LABORATORY_STAFF)


def make_laboratory_director(name: str) -> "User":
    from web.shared.accounts.roles import Role

    return make_user(name, Role.LABORATORY_DIRECTOR)


def make_practice(name: str = "Practice") -> "Practice":
    """A practice the hospital works with, by its name."""
    from web.hospital.lab.models import Practice

    return Practice.objects.add(name=name)


def make_tube() -> "Participant":
    """What a new patient's samples would measure at the hospital's analyser
    stand-in: placeholder CBC values and ferritin. Its number starts their sample IDs."""
    from ml.shared.cohort import CBC_VARS
    from web.hospital.analyser.models import Participant

    return Participant.objects.create(
        seqn=Participant.objects.count() + 1,
        cbc=dict.fromkeys(CBC_VARS, 1.0),
        ferritin=40.0,
    )


def receive_lab_order(
    sample_id: str,
    test: "Test",
    now: "datetime",
    gender: "Gender" = Gender.FEMALE,
    age: int = 32,
    screened: bool = True,
) -> "TestRequest":
    """A lab order as the hospital's lab-order endpoint records it, from the
    practice make_practice() adds; a CBC the practice screened."""
    from web.hospital.lab.models import TestRequest

    return TestRequest.objects.receive(
        practice=make_practice(),
        sample_id=sample_id,
        test=test,
        screened=screened if test.takes_indication() else None,
        gender=gender,
        age=age,
        sample_age_hours=2,
        now=now,
    )


def write_screening_model(
    directory: "Path",
    run_id: str,
    test: dict[float, dict[str, int]],
    stored_at: "datetime",
    local_auroc: float = 0.84,
    leave_out: tuple[str, ...] = (),
    n_features: int = len(FEATURES),
    validation: dict[float, dict[str, int]] | None = None,
) -> "Path":
    """A screening model as the hospital stores it (model_files.py), with its
    confusion matrix at each threshold on the `test` split and on the
    `validation` split (the same counts when none are given)."""
    import torch

    from ml.shared.final_model import Net

    contents = {
        "state_dict": Net(n_features=n_features).state_dict(),
        "run_id": run_id,
        "stored_at": stored_at.isoformat(),
        "public_auroc": 0.87,
        "confusion_matrices": {
            threshold: {"validation": (validation or test)[threshold], "test": counts}
            for threshold, counts in test.items()
        },
        "local_auroc": local_auroc,
    }
    for key in leave_out:
        del contents[key]
    path = directory / f"{run_id}.pt"
    torch.save(contents, path)
    return path


def make_lab_records(
    count: int,
    iron_deficient: int = 0,
    gender: "Gender" = Gender.FEMALE,
    age: int = 30,
    with_ferritin: bool = True,
    screened: bool = True,
    crp: float | None = 1.0,
    ferritin: float | None = None,
) -> None:
    """`count` past patients' lab records, the first `iron_deficient` with ferritin
    below the cutoff; each CBC differs, so each record does. Each is of a sample
    of its own, sent by the practice "Past practice"."""
    from ml.shared.cohort import CBC_VARS
    from web.hospital.cohort.models import LabRecord
    from web.hospital.lab.models import Practice, Sample

    practice = Practice.objects.filter(name="Past practice").first() or make_practice(
        "Past practice"
    )
    # Counted by samples: a test may delete lab records, and their samples stay.
    start = Sample.objects.count()
    samples = Sample.objects.bulk_create(
        Sample(practice=practice, sample_id=f"past-{start + number}")
        for number in range(count)
    )
    LabRecord.objects.bulk_create(
        LabRecord(
            sample=sample,
            gender=gender,
            age=age,
            cbc=dict.fromkeys(CBC_VARS, float(start + number)),
            ferritin=(
                ferritin
                if ferritin is not None
                else (8.0 if number < iron_deficient else 40.0)
            )
            if with_ferritin
            else None,
            screened=screened,
            crp=crp,
        )
        for number, sample in enumerate(samples)
    )


def found_cohort(directory: "Path") -> "pd.DataFrame | None":
    """The training cohort as the startup's code at the hospital finds it in its
    folder, or None when it finds none."""
    import pandas as pd

    from ml.hospital.training_cohort import COHORT_FILE

    training_cohorts = (
        [path for path in directory.iterdir() if path.is_dir()]
        if directory.is_dir()
        else []
    )
    if not training_cohorts:
        return None
    (training_cohort,) = training_cohorts
    return pd.read_parquet(training_cohort / COHORT_FILE)


# Steps of features/hospital/fetch.feature and screening_models.feature, which
# both leave screening models in the world's folder.


@then("the hospital holds no screening model")
def holds_none(world: World) -> None:
    assert list(world["folder"].iterdir()) == []


@then(parsers.parse('"{name}" is unchanged'))
def unchanged(world: World, name: str) -> None:
    assert (world["folder"] / name).read_bytes() == world["before"]


# Steps that more than one module of this party binds. Each scenario module
# sets world["now"] (an autouse fixture), the time the steps record.


@given(parsers.parse('laboratory director "{name}"'))
def laboratory_director(world: World, db: None, name: str) -> None:
    world["director"] = make_laboratory_director(name)


@when("laboratory staff run the analyser")
def run_analyser(world: World, tmp_path: "Path") -> None:
    from web.hospital.lab.models import TestRequest

    test_request = TestRequest.objects.get(pk=world["test_request"].pk)
    try:
        world["test_request"] = test_request.run_analyser(
            directory=world.get("screening_models_dir", tmp_path), now=world["now"]
        )
    except ValidationError as error:
        world["error"] = error


@pytest.fixture
def cohort_dir(tmp_path: "Path") -> "Path":
    """As the hospital's volume holds them: the training cohort and, beside it,
    the privacy budget's ledger the ClientApp may write to."""
    (tmp_path / "budget").mkdir()
    return tmp_path / "cohort"


@given("the laboratory director provided the training cohort")
def provided(world: World, cohort_dir: "Path") -> None:
    from web.hospital.cohort.models import TrainingCohort

    world["earlier"] = TrainingCohort.objects.provide(
        directory=cohort_dir, by=world["director"], now=world["now"]
    )


@when("the laboratory director provides the training cohort")
def provides(world: World, cohort_dir: "Path") -> None:
    from web.hospital.cohort.models import TrainingCohort

    try:
        TrainingCohort.objects.provide(
            directory=cohort_dir, by=world["director"], now=world["now"]
        )
    except ValidationError as error:
        world["error"] = error


@then(parsers.parse('withdrawing is refused with code "{code}"'))
@then(parsers.parse('providing is refused with code "{code}"'))
def refused(world: World, code: str) -> None:
    assert [error.code for error in world["error"].error_list] == [code]


@then(
    parsers.parse(
        "the provided training cohort holds {count:d} past patients opted out of"
        " training since"
    )
)
def opted_out_since(count: int) -> None:
    from web.hospital.cohort.models import TrainingCohort

    provided = TrainingCohort.objects.provided()
    assert provided is not None
    assert provided.opted_out_since() == count
