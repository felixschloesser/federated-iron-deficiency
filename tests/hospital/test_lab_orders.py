"""Scenarios: lab orders in and lab reports out, practice by practice
(features/hospital/lab_orders.feature), against TestRequest.objects; the gRPC
endpoint around them is tests/hospital/test_grpc_server.py."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from django.core.exceptions import ValidationError
from pytest_bdd import given, parsers, scenarios, then, when

from tests.conftest import World
from web.hospital.analyser.models import Participant
from web.hospital.lab.models import Practice, Sample, TestRequest
from web.shared.vocabulary import Gender
from web.shared.vocabulary import Test as OrderedTest

NOW = datetime(2026, 10, 30, 10, 0, tzinfo=UTC)
pytestmark = pytest.mark.django_db

scenarios("hospital/lab_orders.feature")


@given(parsers.parse('hospital "{name}" knows practices "{first}" and "{second}"'))
def knows_practices(name: str, first: str, second: str) -> None:
    for practice in (first, second):
        Practice.objects.add(name=practice)


def receive(
    practice: str,
    sample_id: str,
    test: OrderedTest,
    screened: bool | None = None,
    age: int = 32,
) -> TestRequest:
    """A lab order as the practice sends it: a CBC it screens, unless
    `screened` says otherwise; ferritin with no yes or no."""
    if screened is None and test.takes_indication():
        screened = True
    return TestRequest.objects.receive(
        practice=Practice.objects.get(name=practice),
        sample_id=sample_id,
        test=test,
        screened=screened,
        gender=Gender.FEMALE,
        age=age,
        sample_age_hours=1,
        now=NOW,
    )


SENDS = (
    r'practice "(?P<practice>[^"]+)" (?:sends|sent) a lab order for a CBC'
    r' on sample "(?P<sample_id>[^"]+)"$'
)


@when(parsers.re(SENDS))
@given(parsers.re(SENDS))
def sends(practice: str, sample_id: str) -> None:
    receive(practice, sample_id, OrderedTest.CBC)


@when(
    parsers.parse(
        'practice "{practice}" sends a lab order for a CBC on sample "{sample_id}"'
        " that does not say whether it is screened"
    )
)
def sends_cbc_without_screened(world: World, practice: str, sample_id: str) -> None:
    try:
        TestRequest.objects.receive(
            practice=Practice.objects.get(name=practice),
            sample_id=sample_id,
            test=OrderedTest.CBC,
            screened=None,
            gender=Gender.FEMALE,
            age=32,
            sample_age_hours=1,
            now=NOW,
        )
    except ValidationError as error:
        world["refused"] = error


@when(
    parsers.parse(
        'practice "{practice}" sends a lab order for ferritin on sample'
        ' "{sample_id}" that says it is screened'
    )
)
def sends_ferritin_screened(world: World, practice: str, sample_id: str) -> None:
    try:
        receive(practice, sample_id, OrderedTest.FERRITIN, screened=True)
    except ValidationError as error:
        world["refused"] = error


@then(parsers.parse('the lab order is refused with code "{code}"'))
def lab_order_refused(world: World, code: str) -> None:
    assert [error.code for error in world["refused"].error_dict["screened"]] == [code]


@then(parsers.parse('"{name}" has no test request on sample "{sample_id}"'))
def no_test_request(name: str, sample_id: str) -> None:
    assert not TestRequest.objects.filter(sample__sample_id=sample_id).exists()


@given(
    parsers.parse(
        '"{name}" released a lab report on sample "{sample_id}"'
        ' of practice "{practice}"'
    )
)
def released(name: str, sample_id: str, practice: str, tmp_path: Path) -> None:
    Participant.objects.create(seqn=int(sample_id), cbc={}, ferritin=40.0)
    receive(practice, sample_id, OrderedTest.FERRITIN).run_analyser(
        directory=tmp_path, now=NOW
    )


@when(
    parsers.parse(
        'practice "{practice}" acknowledges the lab report on sample "{sample_id}"'
    )
)
def acknowledges(practice: str, sample_id: str) -> None:
    TestRequest.objects.acknowledge(
        practice=Practice.objects.get(name=practice),
        lab_reports=[(sample_id, OrderedTest.FERRITIN)],
        now=NOW,
    )


@when(
    parsers.parse(
        'practice "{practice}" acknowledges the lab report on sample "{sample_id}"'
        " twice"
    )
)
def acknowledges_twice(world: World, practice: str, sample_id: str) -> None:
    try:
        TestRequest.objects.acknowledge(
            practice=Practice.objects.get(name=practice),
            lab_reports=[(sample_id, OrderedTest.FERRITIN)] * 2,
            now=NOW,
        )
    except ValidationError as error:
        world["refused"] = error


@then("acknowledging is refused as naming a lab report twice")
def refused_twice(world: World) -> None:
    refused = world["refused"].error_dict.values()
    assert [error.code for errors in refused for error in errors] == [
        "duplicate_lab_report"
    ]


def fetched(practice: str) -> list[str]:
    known = Practice.objects.get(name=practice)
    return [
        test_request.sample.sample_id
        for test_request in TestRequest.objects.reports_to_send(known)
    ]


@then(
    parsers.parse(
        'practice "{practice}" fetches the lab report on sample "{sample_id}"'
    )
)
def fetches_report(practice: str, sample_id: str) -> None:
    assert fetched(practice) == [sample_id]


@then(parsers.parse('practice "{practice}" fetches no lab reports'))
def fetches_none(practice: str) -> None:
    assert fetched(practice) == []


OPTS_OUT = (
    r'practice "(?P<practice>[^"]+)" (?:opts|opted) sample "(?P<sample_id>[^"]+)"'
    r" out of training$"
)


@when(parsers.re(OPTS_OUT))
@given(parsers.re(OPTS_OUT))
def opts_out(world: World, practice: str, sample_id: str) -> None:
    try:
        Sample.objects.opt_out(
            practice=Practice.objects.get(name=practice), sample_id=sample_id
        )
    except ValidationError as error:
        world["refused"] = error


def opted_out(practice: str, sample_id: str) -> bool:
    return Sample.objects.get(practice__name=practice, sample_id=sample_id).opted_out


@then(
    parsers.parse(
        '"{name}" holds sample "{sample_id}" of practice "{practice}" as opted out'
        " of training"
    )
)
def holds_as_opted_out(name: str, sample_id: str, practice: str) -> None:
    assert opted_out(practice, sample_id)


@then(
    parsers.parse(
        '"{name}" holds sample "{sample_id}" of practice "{practice}" as not opted out'
    )
)
def holds_as_not_opted_out(name: str, sample_id: str, practice: str) -> None:
    assert not opted_out(practice, sample_id)


@then("opting out is refused as naming an unknown sample")
def refused_unknown_sample(world: World) -> None:
    assert [error.code for error in world["refused"].error_dict["sample_id"]] == [
        "unknown_sample"
    ]


@then(parsers.parse('"{name}" has one test request on sample "{sample_id}"'))
def one_test_request(name: str, sample_id: str) -> None:
    assert TestRequest.objects.filter(sample__sample_id=sample_id).count() == 1


@then(parsers.parse('"{name}" has two samples with sample ID "{sample_id}"'))
def two_samples(name: str, sample_id: str) -> None:
    assert Sample.objects.filter(sample_id=sample_id).count() == 2


@when(parsers.parse('hospital "{name}" registers practice "{practice}"'))
def registers(world: World, name: str, practice: str) -> None:
    try:
        Practice.objects.add(name=practice)
    except ValidationError as error:
        world["refused"] = error


@then("registering is refused as a slug taken")
def refused_slug_taken(world: World) -> None:
    refused = world["refused"].error_dict.values()
    assert [error.code for errors in refused for error in errors] == ["slug_taken"]
    assert Practice.objects.count() == 2


@when(
    parsers.parse(
        'practice "{practice}" sends a lab order for a CBC on sample "{sample_id}"'
        " with age {age:d}"
    )
)
def sends_with_age(world: World, practice: str, sample_id: str, age: int) -> None:
    try:
        receive(practice, sample_id, OrderedTest.CBC, age=age)
    except ValidationError as error:
        world["refused"] = error


@then(parsers.parse('the lab order is refused with code "{code}" on "{field}"'))
def lab_order_refused_on(world: World, code: str, field: str) -> None:
    assert [error.code for error in world["refused"].error_dict[field]] == [code]


@then(
    parsers.parse(
        '"{name}" holds the test request on sample "{sample_id}" with age {age:d}'
    )
)
def holds_age(name: str, sample_id: str, age: int) -> None:
    assert TestRequest.objects.get(sample__sample_id=sample_id).age == age
