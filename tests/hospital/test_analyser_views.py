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
