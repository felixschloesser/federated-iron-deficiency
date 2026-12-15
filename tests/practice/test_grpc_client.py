"""The general practitioner's app sending lab orders and fetching lab reports
over gRPC, and its pages and commands that do. The hospital is the stand-in
tests/practice/fake_laboratory.py: no hospital code, no hospital database; the
real endpoint is held to the same messages by tests/hospital/test_grpc_server.py."""

from datetime import UTC, datetime
from typing import Any

import grpc
import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from pytest_django.asserts import assertContains, assertNotContains
from pytest_django.fixtures import Settings

from tests.practice.conftest import (
    Running,
    collect_and_order,
    make_general_practitioner,
    make_patient,
    suggest_ferritin_on,
)
from tests.practice.fake_laboratory import FakeLaboratory, Key, key_of
from web.practice.ordering import grpc_client
from web.practice.ordering.models import (
    ClinicalIndication,
    Laboratory,
    LabReport,
    Order,
    Patient,
)
from web.shared.accounts.models import User
from web.shared.grpc import messages_pb2
from web.shared.vocabulary import RegisteredSex
from web.shared.vocabulary import Test as OrderedTest

NOW = datetime(2026, 10, 30, 10, 0, tzinfo=UTC)
# The stand-in serves from its own threads; the app's database stays in the test.
pytestmark = pytest.mark.django_db


def latest_sample_id(patient: Patient) -> str:
    """The sample ID of the patient's latest sample."""
    return patient.samples.latest("pk").sample_id.value


@pytest.fixture
def practice(settings: Settings, fake_laboratory: Running) -> Laboratory:
    """Practice "De Ceder", working with the laboratory "AZ Diest"."""
    settings.PARTY_NAME = "De Ceder"
    return Laboratory.objects.create(name="AZ Diest", address=fake_laboratory.address)


@pytest.fixture
def owner() -> User:
    return make_general_practitioner("Dr. Demo A")


# The app against the endpoint: its messages, sent and fetched.


def send_cbc(laboratory: Laboratory, indication: ClinicalIndication) -> Order:
    """Order a CBC for a new patient and send the pending lab orders."""
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    placed = collect_and_order(
        patient=record, test=OrderedTest.CBC, indication=indication, now=NOW
    )
    grpc_client.send_pending_lab_orders(laboratory, now=NOW)
    return placed


def test_a_placed_order_reaches_the_hospital_as_its_lab_order(
    practice: Laboratory, fake_laboratory: Running
) -> None:
    placed = send_cbc(practice, ClinicalIndication.UNEXPLAINED_FATIGUE)
    (sent,) = fake_laboratory.laboratory.lab_orders
    assert sent.sample_id == placed.sample.sample_id.value
    assert sent.test == messages_pb2.TEST_CBC
    # Unexplained fatigue is screened by the shared rule.
    assert sent.screened is True
    assert sent.registered_sex == messages_pb2.REGISTERED_SEX_FEMALE
    assert sent.age == 32
    # Collected and sent at NOW: no timestamp crosses, only the sample's age.
    assert sent.HasField("sample_age_hours")
    assert sent.sample_age_hours == 0
    # The practice by its name's slug, in the call's metadata; no general
    # practitioner.
    assert fake_laboratory.laboratory.callers == ["de-ceder"]


def place_cbc(name: str) -> Order:
    """A CBC order for a new patient, not sent yet."""
    record = make_patient(name, RegisteredSex.FEMALE, 32)
    return collect_and_order(
        patient=record,
        test=OrderedTest.CBC,
        indication=ClinicalIndication.UNEXPLAINED_FATIGUE,
        now=NOW,
    )


AGE_REQUIRED = [("age", "This field is required.")]


def test_a_rejected_lab_order_keeps_its_reason_and_is_sent_no_more(
    practice: Laboratory, fake_laboratory: Running
) -> None:
    """The laboratory's reason for rejection (WHO LQMS 5-4, p. 66) is kept on the
    order, which is never sent again: the general practitioner orders anew."""
    placed = place_cbc("Test Patient 1")
    fake_laboratory.laboratory.rejects[placed.sample.sample_id.value] = AGE_REQUIRED
    grpc_client.send_pending_lab_orders(practice, now=NOW)
    grpc_client.send_pending_lab_orders(practice, now=NOW)
    order = Order.objects.get(pk=placed.pk)
    assert (order.rejected_at, order.confirmed_at) == (NOW, None)
    assert order.reason_for_rejection == "age: This field is required."
    assert fake_laboratory.laboratory.lab_orders == []
    assert len(fake_laboratory.laboratory.callers) == 1


def test_a_rejected_lab_order_holds_back_no_other_and_reports_still_arrive(
    practice: Laboratory, fake_laboratory: Running
) -> None:
    """One lab order the laboratory rejects is that order's fault alone."""
    rejected = place_cbc("Test Patient 2")
    fake_laboratory.laboratory.rejects[rejected.sample.sample_id.value] = AGE_REQUIRED
    accepted = place_cbc("Test Patient 3")
    placed, key = released_ferritin(fake_laboratory.laboratory)
    assert grpc_client.check_for_lab_reports(practice, now=NOW) == 1
    sent = [order.sample_id for order in fake_laboratory.laboratory.lab_orders]
    assert accepted.sample.sample_id.value in sent
    assert LabReport.objects.filter(order=placed).exists()
    assert key in fake_laboratory.laboratory.acknowledged


def test_placing_an_order_the_laboratory_rejects_says_why(
    client: Client, practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    client.force_login(owner)
    url = new_order_url(client, record)
    fake_laboratory.laboratory.rejects[latest_sample_id(record)] = AGE_REQUIRED
    response = client.post(url, follow=True)
    assertContains(
        response, "AZ Diest rejected the lab order: age: This field is required."
    )
    assertNotContains(response, "refused")


def test_the_patient_page_shows_a_rejected_lab_order_and_its_reason(
    client: Client, practice: Laboratory, owner: User
) -> None:
    placed = place_cbc("Test Patient 1")
    placed.reject(reason="age: This field is required.", now=NOW)
    client.force_login(owner)
    response = client.get(
        reverse("practice:patient", kwargs={"pk": placed.sample.patient.pk})
    )
    assertContains(response, "Lab order rejected: age: This field is required.")
    assertContains(response, "Collect a new sample to order again.")
    assertNotContains(response, "Lab order not sent yet")


def test_the_hint_to_order_again_follows_the_order_date(
    client: Client, practice: Laboratory, owner: User
) -> None:
    """The status, then when it was ordered, then what to do, as for a lab
    order awaiting its lab report."""
    placed = place_cbc("Test Patient 1")
    placed.reject(reason="age: This field is required.", now=NOW)
    client.force_login(owner)
    response = client.get(
        reverse("practice:patient", kwargs={"pk": placed.sample.patient.pk})
    )
    html = response.content.decode()
    assert html.index("Lab order rejected") < html.index("Ordered ")
    assert html.index("Ordered ") < html.index("Collect a new sample to order again.")


def test_a_closed_sample_says_its_lab_order_was_rejected(
    client: Client, practice: Laboratory, owner: User
) -> None:
    """Older samples start closed; a rejection shows on their summary all the same."""
    rejected = place_cbc("Test Patient 1")
    rejected.reject(reason="age: This field is required.", now=NOW)
    record = rejected.sample.patient
    collect_and_order(
        patient=record,
        test=OrderedTest.CBC,
        indication=ClinicalIndication.UNEXPLAINED_FATIGUE,
        now=NOW,
    )
    client.force_login(owner)
    response = client.get(reverse("practice:patient", kwargs={"pk": record.pk}))
    assertContains(response, "<small>CBC · Lab order rejected</small>", html=False)


def test_the_orders_page_says_a_lab_order_was_rejected(
    client: Client, practice: Laboratory, owner: User
) -> None:
    placed = place_cbc("Test Patient 1")
    placed.reject(reason="age: This field is required.", now=NOW)
    client.force_login(owner)
    response = client.get(reverse("practice:orders"))
    assertContains(response, '<td data-label="Lab report">Lab order rejected</td>')


# The shared rule (ClinicalIndication.is_screened): a CBC is screened where
# the guidelines order one without ferritin first. Every indication is
# answered; a new one fails here until it is placed on purpose.
SCREENED = {
    ClinicalIndication.SUSPECTED_ANAEMIA: True,
    ClinicalIndication.SUSPECTED_IBS: True,
    ClinicalIndication.UNEXPLAINED_FATIGUE: True,
    ClinicalIndication.START_OF_PREGNANCY: False,
    ClinicalIndication.CKD_FOLLOW_UP: False,
    ClinicalIndication.OTHER: False,
}


@pytest.mark.parametrize("indication", list(ClinicalIndication))
def test_the_lab_order_carries_the_shared_rules_yes_no_never_the_indication(
    practice: Laboratory, fake_laboratory: Running, indication: ClinicalIndication
) -> None:
    """The practice decides whether a CBC is screened and the hospital hears
    only that yes/no (features/hospital/screening.feature): which of the six
    indications, pregnancy included, never crosses."""
    send_cbc(practice, indication)
    (sent,) = fake_laboratory.laboratory.lab_orders
    assert sent.screened is SCREENED[indication]
    assert "indication" not in {field.name for field in sent.DESCRIPTOR.fields}


def released_ferritin(
    laboratory: FakeLaboratory, *, ferritin_suggested: bool = False
) -> tuple[Order, Key]:
    """A patient's ferritin order, analysed and released at the hospital; the
    order and the lab report's sample ID and test."""
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    placed = collect_and_order(
        patient=record, test=OrderedTest.FERRITIN, indication=None, now=NOW
    )
    key = laboratory.release(
        placed.sample.sample_id.value,
        messages_pb2.TEST_FERRITIN,
        NOW,
        ferritin_suggested=ferritin_suggested,
    )
    return placed, key


def test_checking_fetches_a_lab_report_and_acknowledges_it(
    practice: Laboratory, fake_laboratory: Running
) -> None:
    placed, key = released_ferritin(fake_laboratory.laboratory, ferritin_suggested=True)
    assert grpc_client.check_for_lab_reports(practice, now=NOW) == 1
    assert LabReport.objects.get(order=placed).ferritin_suggested is True
    assert key in fake_laboratory.laboratory.acknowledged


def test_a_lab_report_is_fetched_once(
    practice: Laboratory, fake_laboratory: Running
) -> None:
    placed, key = released_ferritin(fake_laboratory.laboratory)
    grpc_client.check_for_lab_reports(practice, now=NOW)
    # The stand-in forgets the acknowledgement: the app still stores it once.
    fake_laboratory.laboratory.acknowledged.discard(key)
    grpc_client.check_for_lab_reports(practice, now=NOW)
    assert LabReport.objects.filter(order=placed).count() == 1


def test_a_lab_report_the_app_cannot_match_is_sent_once(
    practice: Laboratory, fake_laboratory: Running
) -> None:
    """Acknowledged means received: the laboratory stops sending it, so a report
    no order matches never piles up ahead of the others."""
    placed, key = released_ferritin(fake_laboratory.laboratory)
    stranger = fake_laboratory.laboratory.release(
        "999999-1", messages_pb2.TEST_FERRITIN, NOW
    )
    assert grpc_client.check_for_lab_reports(practice, now=NOW) == 1
    assert LabReport.objects.filter(order=placed).exists()
    assert {key, stranger} <= fake_laboratory.laboratory.acknowledged


# Each part of a lab report the practice stores or finds its order by, from its
# descriptor, so a new part is covered too.
PARTS = [
    field.name
    for field in messages_pb2.LabReport.DESCRIPTOR.fields
    if not field.is_repeated
]


@pytest.mark.parametrize("part", PARTS)
def test_a_lab_report_missing_any_part_is_not_stored(
    practice: Laboratory, fake_laboratory: Running, part: str
) -> None:
    """A lab report is complete or not stored: the practice's fields never fill a
    part the hospital left out, such as no ferritin suggestion."""
    placed, key = released_ferritin(fake_laboratory.laboratory)
    full = fake_laboratory.laboratory.reports[key]
    fake_laboratory.laboratory.reports[key] = messages_pb2.LabReport(
        **{
            field.name: getattr(full, field.name)
            for field in full.DESCRIPTOR.fields
            if field.name != part
        }
    )
    assert grpc_client.check_for_lab_reports(practice, now=NOW) == 0
    assert not LabReport.objects.filter(order=placed).exists()
    # Acknowledged by what it said: received, whatever it lacks.
    sent = fake_laboratory.laboratory.reports[key]
    assert fake_laboratory.laboratory.acknowledged == {key_of(sent)}


@pytest.mark.parametrize("part", ["name", "value"])
def test_a_lab_report_with_a_result_missing_any_part_is_not_stored(
    practice: Laboratory, fake_laboratory: Running, part: str
) -> None:
    """A result is a result name and its value: one without either is no result,
    and the practice never guesses it (a value of 0 is sent, and is a value)."""
    placed, key = released_ferritin(fake_laboratory.laboratory)
    report = fake_laboratory.laboratory.reports[key]
    result: dict[str, Any] = {"name": messages_pb2.RESULT_NAME_FERRITIN, "value": 11.0}
    del result[part]
    del report.results[:]
    report.results.append(messages_pb2.Result(**result))
    assert grpc_client.check_for_lab_reports(practice, now=NOW) == 0
    assert not LabReport.objects.filter(order=placed).exists()


def test_a_lab_report_naming_a_result_twice_is_not_stored(
    practice: Laboratory, fake_laboratory: Running
) -> None:
    """One value per result name: of two, the practice never picks one; the
    report is still acknowledged as received."""
    placed, key = released_ferritin(fake_laboratory.laboratory)
    report = fake_laboratory.laboratory.reports[key]
    report.results.append(
        messages_pb2.Result(name=messages_pb2.RESULT_NAME_FERRITIN, value=12.0)
    )
    assert grpc_client.check_for_lab_reports(practice, now=NOW) == 0
    assert not LabReport.objects.filter(order=placed).exists()
    assert key in fake_laboratory.laboratory.acknowledged


# The general practitioner's app in use: its views and command talk to the endpoint.


def new_order_url(client: Client, record: Patient) -> str:
    """Collect a sample from the patient; the ferritin order page on it, beside
    a CBC lab report suggesting ferritin (features/practice/ordering.feature)."""
    client.post(reverse("practice:collect_sample", kwargs={"patient": record.pk}))
    suggest_ferritin_on(record.samples.latest("pk"), NOW)
    return reverse(
        "practice:order",
        kwargs={
            "patient": record.pk,
            "sample": record.samples.latest("pk").pk,
            "test": OrderedTest.FERRITIN,
        },
    )


def test_placing_an_order_sends_its_lab_order(
    client: Client, practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    client.force_login(owner)
    client.post(new_order_url(client, record))
    (sent,) = fake_laboratory.laboratory.lab_orders
    assert sent.sample_id == latest_sample_id(record)
    # A ferritin order carries no screened: it is never screened.
    assert not sent.HasField("screened")
    assert Order.objects.get(test=OrderedTest.FERRITIN).confirmed_at is not None


def test_an_unreachable_hospital_gets_the_order_with_the_next_check(
    client: Client, practice: Laboratory, owner: User
) -> None:
    Laboratory.objects.update(address="127.0.0.1:1")
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    client.force_login(owner)
    response = client.post(new_order_url(client, record), follow=True)
    assertContains(response, "Ferritin ordered on sample")
    assertContains(
        response, "AZ Diest could not be reached, so the lab order is not sent yet."
    )
    assertNotContains(response, "next check")
    assert Order.objects.get(test=OrderedTest.FERRITIN).confirmed_at is None


def test_a_hospital_refusing_a_lab_order_is_not_called_unreachable(
    client: Client, practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    """A message the hospital rejects (INVALID_ARGUMENT) is a fault to report,
    not a network problem to wait out."""
    fake_laboratory.laboratory.refusal = grpc.StatusCode.INVALID_ARGUMENT
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    collect_and_order(
        patient=record, test=OrderedTest.FERRITIN, indication=None, now=NOW
    )
    client.force_login(owner)
    response = client.post(reverse("practice:check_for_reports"), follow=True)
    assertNotContains(response, "could not be reached")
    assertContains(response, "AZ Diest refused a message. Tell the administrator.")
    assertNotContains(response, "INVALID_ARGUMENT")


def test_a_hospital_refusing_a_placed_order_says_so_as_check_does(
    client: Client, practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    """Every page that sends names a refusal in the same words."""
    fake_laboratory.laboratory.refusal = grpc.StatusCode.INVALID_ARGUMENT
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    client.force_login(owner)
    response = client.post(new_order_url(client, record), follow=True)
    assertContains(response, "Ferritin ordered on sample")
    assertContains(response, "AZ Diest refused a message. Tell the administrator.")
    assertNotContains(response, "could not be reached")


def test_check_for_reports_fetches_them(
    client: Client, practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    record = released_ferritin(fake_laboratory.laboratory)[0].sample.patient
    client.force_login(owner)
    response = client.post(reverse("practice:check_for_reports"))
    assert response["Location"] == reverse("practice:orders")
    assertContains(client.get(response["Location"]), "1 new lab report.")
    assert LabReport.objects.filter(order__test=OrderedTest.FERRITIN).exists()
    assert record.samples.get().orders.get(test=OrderedTest.FERRITIN).confirmed_at


def test_check_for_reports_on_a_patients_page_returns_to_it(
    client: Client, practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    record = released_ferritin(fake_laboratory.laboratory)[0].sample.patient
    client.force_login(owner)
    page = reverse("practice:patient", kwargs={"pk": record.pk})
    check = reverse("practice:patient_check_for_reports", kwargs={"patient": record.pk})
    assertContains(client.get(page), f'action="{check}"')
    response = client.post(check)
    assert response["Location"] == page
    assertContains(client.get(page), "1 new lab report.")
    assert LabReport.objects.filter(order__test=OrderedTest.FERRITIN).exists()
    other = reverse("practice:patient_check_for_reports", kwargs={"patient": 0})
    assert client.post(other).status_code == 404


def test_without_a_laboratory_check_for_reports_asks_no_one(
    client: Client, owner: User
) -> None:
    """A practice with no laboratory has not been set up: its pages are the same,
    and checking asks no one and says nothing (add_laboratory sets it up)."""
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    page = reverse("practice:patient", kwargs={"pk": record.pk})
    check = reverse("practice:patient_check_for_reports", kwargs={"patient": record.pk})
    client.force_login(owner)
    assertContains(client.get(reverse("practice:orders")), "Check for reports")
    assertContains(client.get(page), "Check for reports")
    for url, back in (
        (reverse("practice:check_for_reports"), reverse("practice:orders")),
        (check, page),
    ):
        response = client.post(url)
        assert response.status_code == 302
        assert response["Location"] == back
        assert not list(client.get(back).context["messages"])


def test_an_awaited_lab_report_says_how_to_fetch_it(
    client: Client, practice: Laboratory, owner: User
) -> None:
    # No timer fetches lab reports: only Check for reports does.
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    client.force_login(owner)
    client.post(new_order_url(client, record))
    response = client.get(reverse("practice:patient", kwargs={"pk": record.pk}))
    assertContains(response, "<mark>Awaiting lab report</mark>")
    assertContains(response, "<small>Check for reports to fetch it.</small>")


def second_laboratory() -> Laboratory:
    """UZ Leuven, which the practice works with too: unreachable."""
    return Laboratory.objects.create(name="UZ Leuven", address="127.0.0.1:1")


def test_lab_orders_go_only_to_their_samples_laboratory(
    practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    uz_leuven = second_laboratory()
    first = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    second = make_patient("Test Patient 2", RegisteredSex.FEMALE, 40)
    for record, laboratory in ((first, practice), (second, uz_leuven)):
        sample = record.collect_sample(laboratory=laboratory, now=NOW)
        suggest_ferritin_on(sample, NOW)
        sample.place_order(test=OrderedTest.FERRITIN, indication=None, now=NOW)
    assert grpc_client.send_pending_lab_orders(practice, now=NOW) == 1
    assert [sent.sample_id for sent in fake_laboratory.laboratory.lab_orders] == [
        latest_sample_id(first)
    ]
    unsent = Order.objects.get(sample__patient=second, test=OrderedTest.FERRITIN)
    assert unsent.confirmed_at is None


def test_a_laboratory_reports_only_on_the_samples_sent_to_it(
    practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    """A lab report from AZ Diest for a sample that went to UZ Leuven is not
    stored; AZ Diest is told it arrived."""
    uz_leuven = second_laboratory()
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    sample = record.collect_sample(laboratory=uz_leuven, now=NOW)
    suggest_ferritin_on(sample, NOW)
    placed = sample.place_order(test=OrderedTest.FERRITIN, indication=None, now=NOW)
    # AZ Diest releases a lab report on it anyway.
    key = fake_laboratory.laboratory.release(
        sample.sample_id.value, messages_pb2.TEST_FERRITIN, NOW
    )
    assert grpc_client.check_for_lab_reports(practice, now=NOW) == 0
    assert not LabReport.objects.filter(order=placed).exists()
    assert key in fake_laboratory.laboratory.acknowledged


def opt_out_url(record: Patient) -> str:
    return reverse("practice:opt_out_of_training", kwargs={"patient": record.pk})


def test_an_opted_out_patients_samples_are_opted_out_once_each(
    client: Client, practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    """Existing samples hear it at once, one request per sample, each after its
    lab order: the stand-in, like the real endpoint, refuses a sample it never
    received."""
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    for _ in range(2):
        collect_and_order(
            patient=record,
            test=OrderedTest.CBC,
            indication=ClinicalIndication.OTHER,
            now=NOW,
        )
    client.force_login(owner)
    response = client.post(opt_out_url(record))
    assert response["Location"] == reverse("practice:patient", kwargs={"pk": record.pk})
    sent = [order.sample_id for order in fake_laboratory.laboratory.lab_orders]
    assert len(sent) == 2
    assert sorted(fake_laboratory.laboratory.opted_out) == sorted(sent)
    assert record.samples.filter(opt_out_confirmed_at__isnull=False).count() == 2


def test_a_sample_the_laboratory_does_not_know_is_not_opted_out(
    practice: Laboratory, fake_laboratory: Running
) -> None:
    """No confirmed lab order, no opt-out: the laboratory cannot mark a sample
    it does not know."""
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    record.collect_sample(laboratory=practice, now=NOW)
    record.opt_out_of_training(now=NOW)
    grpc_client.send_pending_lab_orders(practice, now=NOW)
    assert fake_laboratory.laboratory.opted_out == []


def test_a_later_samples_opt_out_follows_its_lab_order(
    practice: Laboratory, fake_laboratory: Running
) -> None:
    """A sample collected after the choice: its opt-out goes with its lab
    order, after it."""
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    record.opt_out_of_training(now=NOW)
    placed = collect_and_order(
        patient=record,
        test=OrderedTest.CBC,
        indication=ClinicalIndication.OTHER,
        now=NOW,
    )
    grpc_client.send_pending_lab_orders(practice, now=NOW)
    sample_id = placed.sample.sample_id.value
    assert [order.sample_id for order in fake_laboratory.laboratory.lab_orders] == [
        sample_id
    ]
    assert fake_laboratory.laboratory.opted_out == [sample_id]
    placed.sample.refresh_from_db()
    assert placed.sample.opt_out_confirmed_at == NOW


def test_check_for_reports_names_an_unreachable_laboratory_and_asks_the_others(
    client: Client, practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    second_laboratory()
    released_ferritin(fake_laboratory.laboratory)
    client.force_login(owner)
    response = client.post(reverse("practice:check_for_reports"), follow=True)
    assertContains(response, "UZ Leuven could not be reached. Try again later.")
    assertContains(response, "1 new lab report.")
    assert LabReport.objects.filter(order__test=OrderedTest.FERRITIN).exists()


def test_opting_out_shows_the_standing_choice(
    client: Client, practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    collect_and_order(
        patient=record,
        test=OrderedTest.CBC,
        indication=ClinicalIndication.OTHER,
        now=NOW,
    )
    client.force_login(owner)
    page = reverse("practice:patient", kwargs={"pk": record.pk})
    assertContains(client.get(page), "<button>Opt out of training</button>")
    response = client.post(opt_out_url(record), follow=True)
    assertContains(response, "Test Patient 1 is opted out of training.")
    assertContains(response, "Opted out of training since")
    assertNotContains(response, "<button>Opt out of training</button>")
    assert Patient.objects.get(pk=record.pk).opted_out_at is not None


def test_opting_out_an_unknown_patient_is_not_found(
    client: Client, owner: User
) -> None:
    client.force_login(owner)
    unknown = reverse("practice:opt_out_of_training", kwargs={"patient": 0})
    assert client.post(unknown).status_code == 404


def test_an_unreachable_laboratory_hears_the_opt_out_with_the_next_check(
    client: Client, practice: Laboratory, owner: User, fake_laboratory: Running
) -> None:
    record = make_patient("Test Patient 1", RegisteredSex.FEMALE, 32)
    collect_and_order(
        patient=record,
        test=OrderedTest.CBC,
        indication=ClinicalIndication.OTHER,
        now=NOW,
    )
    Laboratory.objects.update(address="127.0.0.1:1")
    client.force_login(owner)
    response = client.post(opt_out_url(record), follow=True)
    assertContains(
        response, "AZ Diest could not be reached, so the opt-out is not sent yet."
    )
    assert Patient.objects.get(pk=record.pk).opted_out_at is not None
    assert record.samples.get().opt_out_confirmed_at is None
    Laboratory.objects.update(address=fake_laboratory.address)
    client.post(reverse("practice:check_for_reports"))
    assert fake_laboratory.laboratory.opted_out == [latest_sample_id(record)]
    assert record.samples.get().opt_out_confirmed_at is not None


def test_add_laboratory_primary_makes_it_the_primary_one() -> None:
    call_command("add_laboratory", "UZ Leuven", "uz-leuven-grpc:8441")
    call_command("add_laboratory", "AZ Diest", "az-diest-grpc:8441", "--primary")
    primary = Laboratory.objects.primary()
    assert primary is not None
    assert primary.name == "AZ Diest"
    # Adding another without --primary keeps the primary one.
    call_command("add_laboratory", "UZ Leuven", "uz-leuven-grpc:9441")
    assert Laboratory.objects.primary() == primary


def test_add_laboratory_adds_it_then_changes_its_address() -> None:
    call_command("add_laboratory", "UZ Leuven", "uz-leuven-grpc:8441")
    call_command("add_laboratory", "UZ Leuven", "uz-leuven-grpc:9441")
    assert Laboratory.objects.get().address == "uz-leuven-grpc:9441"
