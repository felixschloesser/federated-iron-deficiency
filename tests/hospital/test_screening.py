"""Scenarios: screening a CBC in the lab app with a deployed screening model
(features/hospital/screening.feature)."""

from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest
import torch
from django.db.models import DecimalField, FloatField
from pytest_bdd import given, parsers, scenarios, then

from ml.shared.cohort import CBC_VARS, FEATURES, REFERENCE, eligible
from ml.shared.final_model import (
    Net,
    model_file_path,
    write_contents,
)
from tests.conftest import World
from tests.hospital.conftest import make_laboratory_director, make_practice
from web.hospital.analyser.models import Participant
from web.hospital.deployment.model_files import sha256
from web.hospital.deployment.models import Deployment, TargetSensitivity
from web.hospital.lab.models import (
    Sample,
    ScreeningResult,
    TestRequest,
)
from web.shared.vocabulary import Gender
from web.shared.vocabulary import Test as OrderedTest

# Scenarios: screening a CBC when the analyser runs (features/hospital/screening.feature).

NOW = datetime(2026, 10, 30, 11, 0, tzinfo=UTC)
PRACTICE = "client"
# The test model reads this one CBC value: high scores above the threshold, 0 below.
DECIDING = CBC_VARS[0]
# Standardized, the value is 20 deviations above the reference mean or at it.
SIDES = {
    "above": REFERENCE[DECIDING][0] + 20 * REFERENCE[DECIDING][1],
    "below": REFERENCE[DECIDING][0],
}
pytestmark = pytest.mark.django_db

scenarios("hospital/screening.feature")


@pytest.fixture(autouse=True)
def clock(world: World) -> None:
    """The time this module's shared steps (tests/hospital/conftest.py) record."""
    world["now"] = NOW


def deciding_model() -> dict[str, torch.Tensor]:
    """Weights whose probability is sigmoid(DECIDING - 10): far from 0.5 either way."""
    state = {
        name: torch.zeros_like(value) for name, value in Net().state_dict().items()
    }
    state["net.0.weight"][0, FEATURES.index(DECIDING)] = 1.0
    state["net.3.weight"][0, 0] = 1.0
    state["net.6.weight"][0, 0] = 1.0
    state["net.6.bias"][0] = -10.0
    return state


# Local validation at the thresholds the scenarios deploy at, and the target
# sensitivity that resolves to each: 100% finds all at 0.4, 80% all but two at 0.5.
CONFUSION_MATRICES = {
    0.4: {
        "true_positives": 10,
        "false_negatives": 0,
        "false_positives": 12,
        "true_negatives": 30,
    },
    0.5: {
        "true_positives": 8,
        "false_negatives": 2,
        "false_positives": 5,
        "true_negatives": 37,
    },
}
TARGET_FOR = {0.4: 100, 0.5: 80}


def write_model(directory: Path, run_id: str, local_auroc: float) -> None:
    path = model_file_path(directory, run_id)
    path.unlink(missing_ok=True)  # "changed on disk" replaces the deployed file
    write_contents(
        path,
        {
            "state_dict": deciding_model(),
            "run_id": int(run_id),
            "stored_at": NOW.isoformat(),
            "public_auroc": 0.87,
            "confusion_matrices": {
                threshold: {"validation": counts, "test": counts}
                for threshold, counts in CONFUSION_MATRICES.items()
            },
            "local_auroc": local_auroc,
        },
    )


@given(parsers.parse('screening model "{run_id}"'))
def screening_model(world: World, tmp_path: Path, run_id: str) -> None:
    world["screening_models_dir"] = tmp_path / "screening-models"
    world["screening_models_dir"].mkdir(exist_ok=True)
    write_model(world["screening_models_dir"], run_id, local_auroc=0.84)


@given(
    parsers.parse(
        'the laboratory director deployed "{run_id}" at threshold {threshold:g}'
    )
)
def deployed(world: World, run_id: str, threshold: float) -> None:
    director = make_laboratory_director("Director One")
    TargetSensitivity.objects.set(
        percent=TARGET_FOR[threshold],
        by=director,
        directory=world["screening_models_dir"],
        now=NOW,
    )
    Deployment.objects.deploy(
        run_id=run_id, by=director, directory=world["screening_models_dir"], now=NOW
    )


@given("no screening model has been deployed")
def nothing_deployed() -> None:
    pass


@given(
    parsers.parse(
        'the file of the deployed "{run_id}" is a different model than it was'
    )
)
def changed_on_disk(world: World, run_id: str) -> None:
    deployed(world, run_id, threshold=0.5)
    write_model(world["screening_models_dir"], run_id, local_auroc=0.6)


def lab_sample(
    world: World,
    test: OrderedTest,
    screened: bool | None,
    gender: Gender,
    age: int,
) -> None:
    seqn = 100001
    Participant.objects.create(
        seqn=seqn, cbc={var: 0.0 for var in CBC_VARS}, ferritin=10.0
    )
    world["test_request"] = TestRequest.objects.receive(
        practice=make_practice(PRACTICE),
        sample_id=str(seqn),
        test=test,
        screened=screened,
        gender=gender,
        age=age,
        sample_age_hours=1,
        now=NOW,
    )


@given(parsers.parse("a CBC sample of a woman aged {age:d} the practice screened"))
def eligible_cbc(world: World, age: int) -> None:
    lab_sample(world, OrderedTest.CBC, True, Gender.FEMALE, age)


@given(
    parsers.re(
        r"a CBC sample (?P<screened>the practice screened"
        r"|the practice did not screen),"
        r" gender (?P<gender>\w+), aged (?P<age>\d+)"
    )
)
def cbc(world: World, screened: str, gender: str, age: str) -> None:
    lab_sample(
        world,
        OrderedTest.CBC,
        screened == "the practice screened",
        Gender(gender),
        int(age),
    )


@given(parsers.parse("a ferritin sample of a woman aged {age:d}"))
def ferritin_sample(world: World, age: int) -> None:
    lab_sample(world, OrderedTest.FERRITIN, None, Gender.FEMALE, age)


@given(
    parsers.parse("the deployed screening model scores the sample {side} the threshold")
)
def scores(world: World, side: str) -> None:
    Participant.objects.filter(seqn=int(world["test_request"].sample.sample_id)).update(
        cbc={var: SIDES[side] if var == DECIDING else 0.0 for var in CBC_VARS}
    )


@given(
    parsers.re(r"the analyser (?P<how>reports no value for|leaves out) one CBC value")
)
def value_missing(world: World, how: str) -> None:
    seqn = int(world["test_request"].sample.sample_id)
    cbc: dict[str, float | None] = {var: 0.0 for var in CBC_VARS}
    if how == "leaves out":
        del cbc[DECIDING]
    else:
        cbc[DECIDING] = None
    Participant.objects.filter(seqn=seqn).update(cbc=cbc)


def result_label(test_request: TestRequest) -> str:
    assert test_request.screening_result is not None
    return ScreeningResult(test_request.screening_result).label.lower()


@then(parsers.re(r'the screening result is "(?P<result>[^"]+)"$'))
def screening_result(world: World, result: str) -> None:
    test_request = world["test_request"]
    assert result_label(test_request) == result
    # Only a CBC the model screened names the model.
    screened = result in ("ferritin suggested", "ferritin not suggested")
    assert (test_request.screened_by is not None) is screened


@then("the sample is screened by the model")
def screened(world: World) -> None:
    test_request = world["test_request"]
    assert test_request.screening_result in (
        ScreeningResult.FERRITIN_SUGGESTED,
        ScreeningResult.FERRITIN_NOT_SUGGESTED,
    )
    assert test_request.screened_by is not None


@then(
    parsers.parse(
        'the screening result records screening model "{run_id}",'
        " its SHA-256 and threshold {threshold:g}"
    )
)
def records_screening_model(world: World, run_id: str, threshold: float) -> None:
    screening_model = world["test_request"].screened_by
    assert screening_model.run_id == run_id
    path = model_file_path(world["screening_models_dir"], run_id)
    assert screening_model.sha256 == sha256(path.read_bytes())
    assert screening_model.threshold == threshold


@then("no stored field of the sample or its screening result holds a score")
def no_score(world: World) -> None:
    test_request = world["test_request"]
    for model in (TestRequest, Sample):
        for field in model._meta.concrete_fields:
            assert not isinstance(field, FloatField | DecimalField), field
    # The JSON results are the analyser's values only.
    tube = Participant.objects.get(seqn=int(test_request.sample.sample_id))
    assert test_request.results == tube.measure(OrderedTest.CBC)


@then("the sample has no screening result")
def no_screening_result(world: World) -> None:
    test_request = world["test_request"]
    assert test_request.screening_result is None
    assert test_request.screened_by is None


@then(
    parsers.re(
        r"the lab report is released (?P<suggested>with|without) ferritin suggested"
    )
)
def released(world: World, suggested: str) -> None:
    (test_request,) = TestRequest.objects.reports_to_send(make_practice(PRACTICE))
    assert test_request.pk == world["test_request"].pk
    assert test_request.ferritin_suggested is (suggested == "with")


@pytest.mark.parametrize("gender", Gender)
@pytest.mark.parametrize("age", [17, 18, 49, 50])
def test_the_lab_screens_exactly_whom_the_model_was_trained_on(
    gender: Gender, age: int
) -> None:
    test_request = TestRequest(screened=True, gender=gender, age=age)
    trained_on = eligible(pd.Series([gender.label]), pd.Series([age])).iloc[0]
    assert test_request.is_eligible() is bool(trained_on)
