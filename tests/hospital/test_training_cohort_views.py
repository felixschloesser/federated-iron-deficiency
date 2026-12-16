"""Views of providing the training cohort: who may, what the page shows, where
each action leads."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from django.test import Client
from django.urls import reverse
from pytest_django import DjangoAssertNumQueries
from pytest_django.asserts import assertContains, assertNotContains
from pytest_django.fixtures import Settings

from tests.hospital.conftest import (
    make_lab_records,
    make_laboratory_director,
    make_laboratory_staff_member,
)
from web.hospital.cohort.models import LabRecord, TrainingCohort
from web.hospital.lab.models import Sample
from web.shared.accounts.models import User
from web.shared.accounts.roles import Role

pytestmark = pytest.mark.django_db


@pytest.fixture
def cohort_dir(tmp_path: Path, settings: Settings) -> Path:
    directory = tmp_path / "cohort"
    # The hospital brings the ledger's folder (web/hospital/settings.py).
    (tmp_path / "budget").mkdir()
    settings.TRAINING_COHORT_DIR = directory
    return directory


@pytest.fixture
def director(client: Client) -> User:
    director = make_laboratory_director("Director One")
    client.force_login(director)
    return director


def test_the_page_before_providing(
    client: Client,
    director: User,
    cohort_dir: Path,
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    make_lab_records(520, iron_deficient=20)
    # Session, user with role, the provided cohort, the summary, the decisions.
    with django_assert_num_queries(5):
        response = client.get(reverse("cohort:training_cohort"))
    assert response.status_code == 200
    assert response.context["provided"] is None
    assert (
        response.context["summary"].past_patients,
        response.context["summary"].iron_deficient,
    ) == (520, 20)
    assertContains(response, reverse("cohort:provide"))
    assert reverse("cohort:withdraw") not in response.content.decode()
    assertContains(response, "<button>Provide the training cohort</button>", html=True)
    # The label's definition comes from the cutoffs the training cohort uses.
    assertContains(
        response,
        "Iron deficient: ferritin below 15&nbsp;ng/mL, or below 70&nbsp;ng/mL with"
        " inflammation (CRP above 5&nbsp;mg/L)",
    )


def test_the_page_once_provided_offers_withdrawing(
    client: Client, director: User, cohort_dir: Path
) -> None:
    make_lab_records(520, iron_deficient=20)
    client.post(reverse("cohort:provide"))
    response = client.get(reverse("cohort:training_cohort"))
    provided = response.context["provided"]
    assert provided is not None
    assertContains(response, reverse("cohort:withdraw"))
    assertContains(response, provided.sha256)
    # Providing again replaces it, and the button says so.
    assertContains(
        response, "<button>Replace it with this training cohort</button>", html=True
    )
    assertNotContains(
        response, "<button>Provide the training cohort</button>", html=True
    )
    # What withdrawing does is said beside it.
    assertContains(
        response,
        "Withdrawing ends this hospital's part in a training run from its next round.",
    )


def test_the_page_says_how_many_were_opted_out_since_it_was_provided(
    client: Client, director: User, cohort_dir: Path
) -> None:
    make_lab_records(520, iron_deficient=20)
    client.post(reverse("cohort:provide"))
    for record in LabRecord.objects.order_by("-pk")[:3]:
        Sample.objects.opt_out(
            practice=record.sample.practice, sample_id=record.sample.sample_id
        )
    response = client.get(reverse("cohort:training_cohort"))
    assert response.context["opted_out_since"] == 3
    assertContains(
        response,
        "Since it was provided, practices opted 3 of its past patients out of"
        " training. They stay in it until you replace it.",
    )
    assertContains(response, "It leaves out 3 past patients opted out of training.")


def test_providing_redirects_with_a_message(
    client: Client, director: User, cohort_dir: Path
) -> None:
    make_lab_records(520, iron_deficient=20)
    response = client.post(reverse("cohort:provide"), follow=True)
    assert response.redirect_chain == [(reverse("cohort:training_cohort"), 302)]
    assertContains(response, "Training cohort provided: 520 past patients.")
    assert TrainingCohort.objects.provided() is not None


def test_a_refused_provision_says_why(
    client: Client, director: User, cohort_dir: Path
) -> None:
    make_lab_records(520, iron_deficient=0)
    response = client.post(reverse("cohort:provide"), follow=True)
    assert response.redirect_chain == [(reverse("cohort:training_cohort"), 302)]
    assertContains(response, "holds only one class")
    assert TrainingCohort.objects.provided() is None


def test_withdrawing_redirects_with_a_message(
    client: Client, director: User, cohort_dir: Path
) -> None:
    make_lab_records(520, iron_deficient=20)
    client.post(reverse("cohort:provide"))
    response = client.post(reverse("cohort:withdraw"), follow=True)
    assert response.redirect_chain == [(reverse("cohort:training_cohort"), 302)]
    assertContains(response, "Training cohort withdrawn.")
    assert TrainingCohort.objects.provided() is None


@pytest.mark.parametrize("name", ["cohort:provide", "cohort:withdraw"])
def test_actions_are_post_only(
    client: Client, director: User, cohort_dir: Path, name: str
) -> None:
    assert client.get(reverse(name)).status_code == 405


def test_laboratory_staff_are_sent_to_their_start_page(
    client: Client, cohort_dir: Path
) -> None:
    client.force_login(make_laboratory_staff_member("Lab One"))
    response = client.get(reverse("cohort:training_cohort"), follow=True)
    assert response.redirect_chain == [(reverse("lab:test_requests"), 302)]


def test_only_the_laboratory_director_provides_the_training_cohort(
    client: Client, cohort_dir: Path
) -> None:
    make_lab_records(520, iron_deficient=20)
    client.force_login(make_laboratory_staff_member("Lab One"))
    response = client.post(reverse("cohort:provide"), follow=True)
    assert response.redirect_chain == [(reverse("lab:test_requests"), 302)]
    assertContains(response, "That page is for laboratory directors.")
    assert TrainingCohort.objects.provided() is None
    assert not cohort_dir.exists()


def test_the_laboratory_director_finds_the_page() -> None:
    assert {
        "url": reverse("cohort:training_cohort"),
        "label": "Training cohort",
    } in Role.LABORATORY_DIRECTOR.nav_links()


def test_the_page_shows_the_lab_records_that_have_spent_their_privacy_budget(
    client: Client, director: User, cohort_dir: Path
) -> None:
    from ml.hospital.training import charge
    from ml.hospital.training_cohort import budget_directory, read_training_cohort

    make_lab_records(520, iron_deficient=20)
    TrainingCohort.objects.provide(
        directory=cohort_dir, by=director, now=datetime(2026, 11, 6, tzinfo=UTC)
    )
    response = client.get(reverse("cohort:training_cohort"))
    assertContains(response, "at most tenfold")
    assertNotContains(response, "have trained in 2 runs")
    _, rows = read_training_cohort(cohort_dir, None)
    for run_id in (1, 2):
        charge(budget_directory(cohort_dir), run_id, rows, rounds=1)
    response = client.get(reverse("cohort:training_cohort"))
    assertContains(
        response,
        "Providing now would hold 0 past patients, 0 of them iron deficient. It"
        " leaves out 520 past patients with lab records that have trained in 2 runs.",
    )


@pytest.mark.parametrize(("count", "noun"), [(1, "past patient"), (2, "past patients")])
def test_a_count_of_past_patients_agrees_with_its_noun(
    client: Client, director: User, cohort_dir: Path, count: int, noun: str
) -> None:
    from ml.hospital.training import charge
    from ml.hospital.training_cohort import budget_directory, read_training_cohort

    make_lab_records(520, iron_deficient=20)
    TrainingCohort.objects.provide(
        directory=cohort_dir, by=director, now=datetime(2026, 11, 6, tzinfo=UTC)
    )
    for record in LabRecord.objects.order_by("-pk")[:count]:
        Sample.objects.opt_out(
            practice=record.sample.practice, sample_id=record.sample.sample_id
        )
    _, rows = read_training_cohort(cohort_dir, None)
    # Two runs spend a lab record's whole budget.
    for run_id in (1, 2):
        charge(budget_directory(cohort_dir), run_id, rows[:count], rounds=1)
    make_lab_records(count, crp=None)
    response = client.get(reverse("cohort:training_cohort"))
    assertContains(response, f"It leaves out {count} {noun} opted out of training.")
    assertContains(response, f"It leaves out {count} eligible {noun} without a CRP")
    assertContains(response, f"It leaves out {count} {noun} with lab records")


@pytest.mark.parametrize(("count", "noun"), [(1, "past patient"), (2, "past patients")])
def test_the_summary_count_agrees_with_its_noun(
    client: Client, director: User, cohort_dir: Path, count: int, noun: str
) -> None:
    make_lab_records(count, iron_deficient=count)
    response = client.get(reverse("cohort:training_cohort"))
    assertContains(
        response,
        f"Providing now would hold {count} {noun}, {count} of them iron deficient.",
    )
