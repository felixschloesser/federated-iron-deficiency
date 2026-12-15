"""Scenarios: lab reports for the general practitioner (features/practice/reports.feature)."""

from datetime import UTC, datetime
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from pytest_bdd import given, parsers, scenarios, then, when

from ml.shared.cohort import CBC_VARS
from tests.conftest import World
from tests.practice.conftest import a_laboratory, collect_and_order
from web.practice.ordering.models import (
    ClinicalIndication,
    Laboratory,
    LabReport,
    Order,
    Patient,
)
from web.shared.vocabulary import Test as OrderedTest

NOW = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
# A distinct value per CBC variable, so a value under the wrong name shows.
CBC = {var: float(index) for index, var in enumerate(CBC_VARS, 1)}
pytestmark = pytest.mark.django_db

scenarios("practice/reports.feature")


def order(patient: Patient, test: OrderedTest) -> Order:
    return collect_and_order(
        patient=patient,
        test=test,
        indication=ClinicalIndication.UNEXPLAINED_FATIGUE
        if test.takes_indication()
        else None,
        now=NOW,
    )


def lab_report(
    world: World,
    patient: str,
    test: OrderedTest,
    results: dict[str, float],
    *,
    ferritin_suggested: bool,
) -> None:
    placed = order(world["patients"][patient], test)
    world["sent"] = {
        "sample_id": placed.sample.sample_id.value,
        "test": test.value,
        "results": list(results.items()),
        "ferritin_suggested": ferritin_suggested,
        "released_at": NOW,
    }
    world["lab_report"] = LabReport.objects.receive(
        laboratory=placed.sample.laboratory, **world["sent"], now=NOW
    )
    world["results"] = results


@given(
    parsers.re(
        r'a CBC lab report for "(?P<patient>[^"]+)"'
        r" (?P<suggested>with|without) ferritin suggested"
    )
)
def cbc_lab_report(world: World, patient: str, suggested: str) -> None:
    lab_report(
        world, patient, OrderedTest.CBC, CBC, ferritin_suggested=suggested == "with"
    )


@given(
    parsers.parse(
        'a ferritin lab report for "{patient}" with ferritin {ferritin:g} ng/mL'
    )
)
def ferritin_lab_report(world: World, patient: str, ferritin: float) -> None:
    lab_report(
        world,
        patient,
        OrderedTest.FERRITIN,
        {"LBXFER": ferritin},
        ferritin_suggested=False,
    )


@given(parsers.parse('a ferritin lab report for "{patient}" without a value'))
def ferritin_without_value(world: World, patient: str) -> None:
    lab_report(world, patient, OrderedTest.FERRITIN, {}, ferritin_suggested=False)


@given(parsers.parse('a ferritin order for "{patient}"'))
def ferritin_order(world: World, patient: str) -> None:
    world["order"] = order(world["patients"][patient], OrderedTest.FERRITIN)


def sends(world: World, laboratory: Laboratory, **sent: Any) -> None:
    """The laboratory sends a lab report; a refusal is kept for the Then step."""
    try:
        LabReport.objects.receive(laboratory=laboratory, **sent, now=NOW)
    except ValidationError as error:
        world["error"] = error


@when("the laboratory sends the lab report again")
def sends_again(world: World) -> None:
    sends(world, world["lab_report"].order.sample.laboratory, **world["sent"])


@when("another laboratory sends the lab report again")
def another_sends_again(world: World) -> None:
    other = Laboratory.objects.create(name="UZ Leuven", address="127.0.0.1:1")
    sends(world, other, **world["sent"])


@when(parsers.parse('a laboratory sends a lab report on sample "{sample_id}"'))
def sends_on_unknown_sample(world: World, sample_id: str) -> None:
    sends(
        world,
        a_laboratory(),
        sample_id=sample_id,
        test=OrderedTest.FERRITIN.value,
        results=[("LBXFER", 11.0)],
        ferritin_suggested=False,
        released_at=NOW,
    )


@when("the laboratory sends a lab report on it naming ferritin twice")
def sends_ferritin_twice(world: World) -> None:
    placed = world["order"]
    sends(
        world,
        placed.sample.laboratory,
        sample_id=placed.sample.sample_id.value,
        test=placed.test,
        results=[("LBXFER", 11.0), ("LBXFER", 12.0)],
        ferritin_suggested=False,
        released_at=NOW,
    )


@then(parsers.parse('"{patient}" has {count:d} lab report'))
def has_lab_reports(world: World, patient: str, count: int) -> None:
    patient_record = world["patients"][patient]
    reports = LabReport.objects.filter(order__sample__patient=patient_record)
    assert reports.count() == count


@then(parsers.parse('the lab report is refused with code "{code}"'))
def refused(world: World, code: str) -> None:
    (field_errors,) = world["error"].error_dict.values()
    assert [error.code for error in field_errors] == [code]


@when("ferritin is ordered on the lab report's sample")
@given("a ferritin order on the lab report's sample")
def ferritin_on_the_sample(world: World) -> None:
    sample = world["lab_report"].order.sample
    sample.place_order(
        test=OrderedTest.FERRITIN,
        indication=None,
        now=NOW,
    )


@then(
    parsers.parse(
        'the lab report shows "{name}" in "{unit}" with the analyser\'s value'
    )
)
def shows_value(world: World, name: str, unit: str) -> None:
    (value,) = [value for value in world["lab_report"].values() if value.name == name]
    assert value.unit == unit
    assert value.value == world["results"][value.variable]


@then("the lab report shows 13 values in the order of the CBC")
def thirteen_values(world: World) -> None:
    assert [value.variable for value in world["lab_report"].values()] == CBC_VARS


@then("the lab report shows no values")
def no_values(world: World) -> None:
    assert world["lab_report"].values() == []


@then(parsers.parse('the lab report\'s comment is "{comment}"'))
def comment(world: World, comment: str) -> None:
    assert world["lab_report"].comment == comment


@then(parsers.parse('the lab report\'s note is "{note}"'))
def note(world: World, note: str) -> None:
    assert world["lab_report"].note == note


@then("the lab report has no note")
def no_note(world: World) -> None:
    assert world["lab_report"].note == ""


def marks(patient: Patient) -> bool:
    """Whether the patient list marks the patient, as its view annotates it."""
    return (
        Patient.objects.with_ferritin_suggested().get(pk=patient.pk).ferritin_suggested
    )


@then(parsers.parse('"{patient}" is marked ferritin suggested'))
def marked(world: World, patient: str) -> None:
    assert marks(world["patients"][patient])


@then(parsers.parse('"{patient}" is not marked ferritin suggested'))
def not_marked(world: World, patient: str) -> None:
    assert not marks(world["patients"][patient])


@then("the lab report has no comment")
def no_comment(world: World) -> None:
    assert world["lab_report"].comment == ""


def offered(world: World) -> bool:
    return bool(world["lab_report"].ferritin_order_offered())


@then("ordering ferritin is offered on the lab report")
def ferritin_offered(world: World) -> None:
    assert offered(world)


@then("ordering ferritin is not offered on the lab report")
def ferritin_not_offered(world: World) -> None:
    assert not offered(world)


def test_every_cbc_value_and_ferritin_has_a_name_in_cbc_order() -> None:
    from web.shared.vocabulary import ResultName

    assert [name.value for name in ResultName] == [
        *CBC_VARS,
        "LBXFER",
    ]


@pytest.mark.parametrize(
    ("value", "shown"), [(7.0, "7"), (4.16, "4.16"), (10.7, "10.7"), (363.0, "363")]
)
def test_a_value_shows_as_measured(value: float, shown: str) -> None:
    from web.practice.ordering.models import ResultValue

    assert ResultValue("LBXHGB", "Hemoglobin", "g/dL", value).shown == shown
