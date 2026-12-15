"""Scenarios: opting out of training (features/practice/opt_out.feature)."""

from datetime import UTC, datetime, timedelta

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from tests.conftest import World
from tests.practice.conftest import a_laboratory, make_patient
from web.practice.ordering.models import ClinicalIndication, Laboratory, Patient, Sample
from web.shared.vocabulary import RegisteredSex
from web.shared.vocabulary import Test as OrderedTest

NOW = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

pytestmark = pytest.mark.django_db

scenarios("practice/opt_out.feature")


def indication_named(text: str) -> ClinicalIndication:
    return {choice.label.lower(): choice for choice in ClinicalIndication}[text]


@given(parsers.parse('"{general_practitioner}" collected a sample from "{patient}"'))
def collect(world: World, general_practitioner: str, patient: str) -> None:
    world["sample"] = world["patients"][patient].collect_sample(
        laboratory=a_laboratory(), now=NOW
    )


@given(
    parsers.parse(
        '"{general_practitioner}" collected a sample from "{patient}"'
        ' for laboratory "{laboratory}"'
    )
)
def collect_for(
    world: World, general_practitioner: str, patient: str, laboratory: str
) -> None:
    record = world["patients"].get(patient) or make_patient(
        patient, RegisteredSex.FEMALE, 40
    )
    record.collect_sample(
        laboratory=Laboratory.objects.add(
            name=laboratory, address="127.0.0.1:1", primary=False
        ),
        now=NOW,
    )


@then(parsers.parse('the opt-out of "{patient}" goes to "{first}" and "{second}"'))
def opt_out_goes_to(world: World, patient: str, first: str, second: str) -> None:
    laboratories = world["patients"][patient].laboratories().order_by("name")
    assert [laboratory.name for laboratory in laboratories] == [first, second]


OPTS_OUT = (
    r'"(?P<patient>[^"]+)" (?:opts|opted) out of training(?P<later> an hour later)?$'
)


@when(parsers.re(OPTS_OUT))
@given(parsers.re(OPTS_OUT))
def opts_out(world: World, patient: str, later: str | None) -> None:
    world["patients"][patient].opt_out_of_training(
        now=NOW + timedelta(hours=1) if later else NOW
    )


@then(parsers.parse('"{patient}" is opted out of training since the current time'))
@then(parsers.parse('"{patient}" is opted out of training since the first time'))
def opted_out_since(patient: str) -> None:
    assert Patient.objects.get(name=patient).opted_out_at == NOW


@then(parsers.parse('no sample of "{patient}" awaits its opt-out'))
def no_sample_awaits(patient: str) -> None:
    assert not Sample.objects.awaiting_opt_out().exists()


@then(parsers.parse('the sample of "{patient}" awaits its opt-out'))
def sample_awaits(world: World, patient: str) -> None:
    assert list(Sample.objects.awaiting_opt_out()) == [world["sample"]]


ORDERS_CBC = (
    r'"(?P<general_practitioner>[^"]+)" (?:orders|ordered) a CBC for'
    r' "(?P<patient>[^"]+)" with indication (?P<indication>.+)$'
)


@when(parsers.re(ORDERS_CBC))
@given(parsers.re(ORDERS_CBC))
def order_cbc(
    world: World, general_practitioner: str, patient: str, indication: str
) -> None:
    world["order"] = (
        world["patients"][patient]
        .samples.latest("pk")
        .place_order(
            test=OrderedTest.CBC, indication=indication_named(indication), now=NOW
        )
    )


@when("the laboratory confirms the lab order")
@given("the laboratory confirmed the lab order")
def laboratory_confirms_lab_order(world: World) -> None:
    world["order"].confirm(now=NOW)


@given("the laboratory rejected the lab order")
def laboratory_rejects_lab_order(world: World) -> None:
    world["order"].reject(reason="age: This field is required.", now=NOW)


@when("the laboratory confirms the sample's opt-out")
@given("the laboratory confirmed the sample's opt-out")
def laboratory_confirms_opt_out(world: World) -> None:
    world["sample"].confirm_opt_out(now=NOW)


@then(
    parsers.parse(
        'a laboratory confirmed the opt-out of "{patient}" for {confirmed:d} of'
        " {samples:d} samples"
    )
)
def confirmed_for(patient: str, confirmed: int, samples: int) -> None:
    progress = Patient.objects.get(name=patient).opt_out_confirmations()
    assert (progress.confirmed, progress.samples) == (confirmed, samples)
