"""Views of deploying models: who may, what the Models page shows."""

from datetime import UTC, datetime
from pathlib import Path

import grpc
import pytest
from django.test import Client
from django.urls import reverse
from pytest_django import DjangoAssertNumQueries
from pytest_django.asserts import assertContains, assertNotContains
from pytest_django.fixtures import Settings

from tests.hospital.conftest import (
    make_laboratory_director,
    make_laboratory_staff_member,
    write_screening_model,
)
from web.hospital.deployment import views
from web.hospital.deployment.models import Deployment, TargetSensitivity
from web.shared.accounts.models import User

pytestmark = pytest.mark.django_db
VALIDATION = {
    0.2: {
        "true_positives": 10,
        "false_negatives": 0,
        "false_positives": 20,
        "true_negatives": 22,
    },
    0.4: {
        "true_positives": 9,
        "false_negatives": 1,
        "false_positives": 12,
        "true_negatives": 30,
    },
    0.5: {
        "true_positives": 7,
        "false_negatives": 3,
        "false_positives": 5,
        "true_negatives": 37,
    },
}


@pytest.fixture
def screening_models_dir(tmp_path: Path, settings: Settings) -> Path:
    directory = tmp_path / "screening-models"
    directory.mkdir()
    settings.SCREENING_MODELS_DIR = directory
    stored_at = datetime(2026, 10, 30, 9, 0, tzinfo=UTC)
    write_screening_model(directory, "1", VALIDATION, stored_at)
    (directory / "2.pt").write_bytes(b"not a model")
    return directory


@pytest.fixture
def director(client: Client) -> User:
    director = make_laboratory_director("Director One")
    client.force_login(director)
    return director


def set_target(client: Client, percent: str) -> None:
    client.post(reverse("deployment:screening_models"), {"percent": percent})


def test_models_page(
    client: Client,
    director: User,
    screening_models_dir: Path,
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    # Session, user with role, deployed screening model, target sensitivity,
    # target sensitivities and deployments for the history.
    with django_assert_num_queries(6):
        response = client.get(reverse("deployment:screening_models"))
    assertContains(
        response,
        '<h3>Screening model of <span class="no-wrap">30 Oct 2026, 10:00</span></h3>',
        html=True,
    )
    # Without a target sensitivity nothing can be deployed, so nothing offers to.
    assertContains(response, "No target sensitivity is set")
    assertContains(
        response, '<button class="secondary">Show what it costs</button>', html=True
    )
    assertNotContains(response, "See what each target would cost")
    assertNotContains(response, "Set the target sensitivity to")
    assertNotContains(response, "Deploy Screening model")
    for percent in ("80", "85", "90", "95", "100"):
        assertContains(response, f'name="percent" value="{percent}"', count=1)
    assertContains(
        response, "Set a target sensitivity to see what this screening model costs"
    )
    assertContains(
        response,
        "<p><strong>Performs here as on public data</strong>: AUROC 0.84"
        ' here <span class="no-wrap">(95% CI 0.68–1.00)</span>, 0.87 on public'
        " data.</p>",
        html=True,
    )
    # The unreadable file is no screening model: it is not listed.
    assertContains(response, "<small>run 1</small>", count=1)
    assertNotContains(response, "<small>run 2</small>")
    assertContains(response, "No screening model is deployed")


def test_a_screening_model_at_the_target_sensitivity(
    client: Client, director: User, screening_models_dir: Path
) -> None:
    set_target(client, "90")
    response = client.get(reverse("deployment:screening_models"))
    # 90% resolves to 0.4: 0.5 finds only 7 of 10.
    assertContains(
        response,
        "The threshold for 90% is 0.40. It is the highest at which the model"
        " suggests ferritin for at least 90% of the iron-deficient past patients of"
        " the validation split (9 of 10).",
    )
    assertContains(
        response,
        "Its cost: at this threshold it suggests ferritin for 12 of 42 past"
        " patients without iron deficiency on the test split.",
    )
    assertContains(
        response,
        "The shares below are measured on the test split, which did not pick the"
        " threshold, so they can fall short of 90% or exceed it. With few past"
        " patients the threshold itself is uncertain.",
    )
    for term, measure in (
        ("Sensitivity", '9 of 10 (90%; <span class="no-wrap">95% CI 60–98%</span>)'),
        ("Specificity", '30 of 42 (71%; <span class="no-wrap">95% CI 56–83%</span>)'),
        (
            "Positive predictive value",
            '9 of 21 (43%; <span class="no-wrap">95% CI 24–63%</span>)',
        ),
        (
            "Negative predictive value",
            '30 of 31 (97%; <span class="no-wrap">95% CI 84–99%</span>)',
        ),
    ):
        assertContains(response, f"<dt>{term}</dt>", count=1, html=True)
        assertContains(response, measure, count=1)
    assertContains(
        response,
        "Iron deficient: ferritin below 15&nbsp;ng/mL, or below 70&nbsp;ng/mL with"
        " inflammation (CRP above 5&nbsp;mg/L)",
    )
    # One row per threshold is gone: the page shows the target's only.
    assertNotContains(response, "7 of 10")


def test_previewing_a_target_sensitivity_changes_nothing(
    client: Client, director: User, screening_models_dir: Path
) -> None:
    set_target(client, "90")
    response = client.get(reverse("deployment:screening_models"), {"percent": "100"})
    assertContains(response, "Showing what 100% would cost; the target is still 90%.")
    # 100% resolves to the lowest threshold, 0.2, which finds all 10.
    assertContains(
        response,
        "The threshold for 100% is 0.20. It is the highest at which the model"
        " suggests ferritin for at least 100% of the iron-deficient past patients"
        " of the validation split (10 of 10).",
    )
    assertContains(
        response,
        "Its cost: at this threshold it suggests ferritin for 20 of 42 past"
        " patients without iron deficiency on the test split.",
    )
    assertContains(response, "or exceed it. With few past patients")
    # One set of radios: they show a target's cost, and one button sets it.
    assertContains(response, 'name="percent" value="100"', count=2)
    assertContains(
        response, 'name="percent" value="100" required id="id_percent_4" checked'
    )
    assertContains(
        response,
        '<input type="hidden" name="percent" value="100">'
        "<button>Set the target sensitivity to 100%</button>",
        html=True,
    )
    # Deploying deploys at the target in force, so it waits until 100% is set.
    assertNotContains(response, "Deploy Screening model")
    assert [target.percent for target in TargetSensitivity.objects.all()] == [90]


def test_previewing_a_target_sensitivity_not_on_offer_is_not_found(
    client: Client, director: User, screening_models_dir: Path
) -> None:
    response = client.get(reverse("deployment:screening_models"), {"percent": "75"})
    assert response.status_code == 404


def test_setting_the_target_sensitivity_redirects_with_a_message(
    client: Client, director: User, screening_models_dir: Path
) -> None:
    response = client.post(
        reverse("deployment:screening_models"), {"percent": "90"}, follow=True
    )
    assert response.redirect_chain == [(reverse("deployment:screening_models"), 302)]
    assertContains(response, "Target sensitivity set to 90%.")
    assertContains(response, "Now <strong>90%</strong>, set by director-one")
    # The target shown is the one in force: nothing left to set.
    assertNotContains(response, "Set the target sensitivity to")
    assertContains(
        response, 'name="percent" value="90" required id="id_percent_2" checked'
    )
    assertContains(
        response,
        'aria-label="Deploy Screening model of 30 Oct 2026, 10:00 at 90%"',
    )
    assert TargetSensitivity.objects.get().set_by == director


@pytest.mark.parametrize("posted", [{}, {"percent": "75"}, {"percent": "high"}])
def test_setting_no_target_sensitivity_says_so_beside_the_field(
    client: Client,
    director: User,
    screening_models_dir: Path,
    posted: dict[str, str],
) -> None:
    response = client.post(reverse("deployment:screening_models"), posted)
    assert response.status_code == 200
    assertContains(response, "Choose a target sensitivity.")
    assert not TargetSensitivity.objects.exists()


def test_deploying_redirects_with_a_message(
    client: Client, director: User, screening_models_dir: Path
) -> None:
    set_target(client, "90")
    url = reverse("deployment:deploy", kwargs={"run_id": "1"})
    response = client.post(url, follow=True)
    assert response.redirect_chain == [(reverse("deployment:screening_models"), 302)]
    assertContains(
        response,
        "Screening model of 30 Oct 2026, 10:00 deployed at threshold 0.40 (target 90%).",
    )
    deployment = Deployment.objects.get()
    screening_model = deployment.deployed_screening_model
    assert (screening_model.run_id, screening_model.threshold) == ("1", 0.4)
    assert deployment.deployed_by == director
    assertContains(response, "Deployed at threshold 0.40")
    # The history names both decisions and who made them.
    assertContains(response, "<td>Target sensitivity set to 90%</td>", html=True)
    assertContains(
        response,
        "<td>Screening model of 30 Oct 2026, 10:00 deployed at threshold 0.40"
        " (target 90%)</td>",
        html=True,
    )
    assertContains(response, "<td>director-one</td>", count=2, html=True)


def test_deploying_before_a_target_sensitivity_says_so(
    client: Client, director: User, screening_models_dir: Path
) -> None:
    url = reverse("deployment:deploy", kwargs={"run_id": "1"})
    response = client.post(url, follow=True)
    assertContains(
        response, "Set a target sensitivity before deploying a screening model."
    )
    assert not Deployment.objects.exists()


def test_a_refused_deployment_says_why(
    client: Client, director: User, screening_models_dir: Path
) -> None:
    set_target(client, "90")
    url = reverse("deployment:deploy", kwargs={"run_id": "2"})
    response = client.post(url, follow=True)
    assertContains(response, "There is no readable model of run 2.")
    assert not Deployment.objects.exists()


def test_deploy_is_post_only(
    client: Client, director: User, screening_models_dir: Path
) -> None:
    url = reverse("deployment:deploy", kwargs={"run_id": "1"})
    assert client.get(url).status_code == 405


def test_laboratory_staff_are_sent_to_their_start_page(
    client: Client, screening_models_dir: Path
) -> None:
    client.force_login(make_laboratory_staff_member("Lab One"))
    response = client.get(reverse("deployment:screening_models"), follow=True)
    assert response.redirect_chain == [(reverse("lab:test_requests"), 302)]
    assertContains(response, "That page is for laboratory directors.")


def test_only_the_laboratory_director_deploys(
    client: Client, director: User, screening_models_dir: Path
) -> None:
    set_target(client, "90")
    client.force_login(make_laboratory_staff_member("Lab One"))
    response = client.post(
        reverse("deployment:deploy", kwargs={"run_id": "1"}), follow=True
    )
    assert response.redirect_chain == [(reverse("lab:test_requests"), 302)]
    assertContains(response, "That page is for laboratory directors.")
    assert not Deployment.objects.exists()


def test_a_file_not_named_after_a_run_is_no_screening_model(
    screening_models_dir: Path,
) -> None:
    from web.hospital.deployment.model_files import screening_models

    (screening_models_dir / "1.pt").rename(screening_models_dir / "run123.pt")
    (screening_models_dir / "2.pt").unlink()
    assert screening_models(screening_models_dir) == []


def test_without_a_screening_models_folder(
    client: Client, director: User, settings: Settings, tmp_path: Path
) -> None:
    settings.SCREENING_MODELS_DIR = tmp_path / "absent"
    assertContains(
        client.get(reverse("deployment:screening_models")),
        "No screening model fetched yet.",
    )


class Unavailable(grpc.RpcError):
    """What a call to an address nothing listens on raises."""

    def code(self) -> grpc.StatusCode:
        return grpc.StatusCode.UNAVAILABLE


def test_fetching_from_an_unreachable_startup_says_so(
    client: Client,
    director: User,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    screening_models_dir: Path,
) -> None:
    def unreachable_startup(*, now: datetime) -> list[int]:
        raise Unavailable

    settings.STARTUP_ADDRESS = "127.0.0.1:1"
    monkeypatch.setattr(views, "fetch_screening_models", unreachable_startup)
    response = client.post(reverse("deployment:fetch_screening_models"), follow=True)
    assert response.redirect_chain == [(reverse("deployment:screening_models"), 302)]
    assertContains(response, "The startup could not be reached. Try again later.")


def test_fetching_without_a_training_cohort_says_to_provide_it_first(
    client: Client,
    director: User,
    settings: Settings,
    screening_models_dir: Path,
    tmp_path: Path,
) -> None:
    settings.STARTUP_ADDRESS = "127.0.0.1:1"
    settings.TRAINING_COHORT_DIR = tmp_path / "no-cohort"
    response = client.post(reverse("deployment:fetch_screening_models"), follow=True)
    assertContains(
        response,
        "Provide the training cohort first: screening models are validated on it.",
    )
    assertNotContains(response, "could not be reached")
