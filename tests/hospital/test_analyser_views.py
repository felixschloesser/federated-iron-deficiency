"""The analyser run from the To analyse page: what laboratory staff are told and
what the Analysed page shows of a screening that could not run
(features/hospital/screening.feature has the screening itself)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import Settings

from tests.hospital.conftest import (
    make_laboratory_staff_member,
    make_tube,
    receive_lab_order,
)
from web.hospital.analyser import port
from web.hospital.lab.models import ScreeningResult, TestRequest
from web.shared.vocabulary import Test as OrderedTest

NOW = datetime(2026, 10, 29, 10, 0, tzinfo=UTC)

pytestmark = pytest.mark.django_db


def test_staff_are_told_to_tell_the_director_and_see_no_screening_result(
    client: Client, settings: Settings, tmp_path: Path
) -> None:
    """The screening result is the model's inference about the patient; staff
    need none of it. A screening model problem is about the hospital, so they
    are told to tell the laboratory director."""
    settings.SCREENING_MODELS_DIR = tmp_path
    receive_lab_order(str(make_tube().seqn), OrderedTest.CBC, NOW)
    test_request = TestRequest.objects.select_related("sample").get()
    client.force_login(make_laboratory_staff_member("Lab One"))
    response = client.post(
        reverse("lab:analyse", kwargs={"pk": test_request.pk}), follow=True
    )
    sample_id = test_request.sample.sample_id
    expected = (
        f"Sample {sample_id}: CBC analysed, lab report released without screening."
        " Tell the laboratory director."
    )
    assert [str(message) for message in response.context["messages"]] == [expected]
    page = client.get(reverse("lab:analysed")).content.decode()
    assert sample_id in page
    assert "Screening result" not in page
    for label in ScreeningResult.labels:
        assert label not in page, label


@pytest.mark.parametrize("sample_id", ["²", "٣", "12a", "", "999"])
def test_the_analyser_has_no_tube_for_a_sample_id_that_is_not_a_plain_number(
    sample_id: str,
) -> None:
    """Only ASCII digits are an NHANES sequence number: a superscript or another
    script's digit passes str.isdigit but not int(), which would be a 500."""
    for _ in range(3):  # a tube numbered 3 exists: "٣" is not its sample ID
        make_tube()
    assert port.measure(sample_id, OrderedTest.CBC) is None


def test_the_analyser_measures_the_tube_of_a_numeric_sample_id() -> None:
    tube = make_tube()
    assert port.measure(str(tube.seqn), OrderedTest.CBC) == tube.measure(
        OrderedTest.CBC
    )


@pytest.mark.parametrize("sample_id", ["²", "٣"])
def test_analysing_a_sample_id_with_no_tube_says_so_instead_of_failing(
    client: Client, sample_id: str
) -> None:
    receive_lab_order(sample_id, OrderedTest.FERRITIN, NOW)
    test_request = TestRequest.objects.get()
    client.force_login(make_laboratory_staff_member("Lab One"))
    response = client.post(
        reverse("lab:analyse", kwargs={"pk": test_request.pk}), follow=True
    )
    assert "The analyser has no tube for this sample ID." in [
        str(message) for message in response.context["messages"]
    ]
