"""Views of the startup's training runs: who may, what the Training runs page shows."""

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse
from pytest_django import DjangoAssertNumQueries
from pytest_django.asserts import assertContains, assertNotContains, assertRedirects
from pytest_django.fixtures import Settings

from ml.shared.final_model import Net
from ml.startup.final_models import no_model_marker_path, write_final_model
from tests.startup.conftest import make_data_scientist
from web.startup.training.forms import SubmitRunForm
from web.startup.training.models import Recipient, Release

pytestmark = pytest.mark.django_db


@pytest.fixture
def final_models_dir(tmp_path: Path, settings: Settings) -> Path:
    directory = tmp_path / "final-models"
    directory.mkdir()
    settings.FINAL_MODELS_DIR = directory
    write_final_model(
        directory,
        run_id=7,
        state_dict=Net().state_dict(),
        public_auroc=0.861,
        run_configuration={},
        stored_at=datetime(2026, 10, 30, 9, 0, tzinfo=UTC),
    )
    return directory


def test_final_models_page(
    client: Client,
    final_models_dir: Path,
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    client.force_login(make_data_scientist("Data One"))
    # Session, user with role, releases (their fetches are read only when there are any).
    with django_assert_num_queries(3):
        response = client.get(reverse("training:models"))
    assertContains(
        response,
        '<h2>Final model of <span class="no-wrap">30 Oct 2026, 10:00</span></h2>',
        html=True,
    )
    for term, value in (("Run", "7"), ("AUROC on public data", "0.86")):
        assertContains(response, f"<dt>{term}</dt><dd>{value}</dd>", html=True)
    assertContains(response, "<p>Not released</p>", html=True)


def test_the_final_models_page_names_the_hospitals_that_fetched_it(
    client: Client, final_models_dir: Path
) -> None:
    scientist = make_data_scientist("Data One")
    now = datetime(2026, 10, 30, 12, 0, tzinfo=UTC)
    Release.objects.release(
        final_model_run_id="7",
        released_by=scientist,
        directory=final_models_dir,
        now=now,
    )
    Release.objects.record_fetched(
        recipient=Recipient.objects.add(name="UZ Leuven"), run_ids=["7"], now=now
    )
    client.force_login(scientist)
    response = client.get(reverse("training:models"))
    assertContains(response, "<p>Fetched by UZ Leuven</p>", html=True)


def test_a_final_models_run_configuration_is_listed(
    client: Client, final_models_dir: Path
) -> None:
    from ml.shared.final_model import Net
    from ml.startup.final_models import write_final_model

    write_final_model(
        final_models_dir,
        run_id=8,
        state_dict=Net().state_dict(),
        public_auroc=0.8,
        run_configuration={"num-server-rounds": 5, "batch-size": 128},
        stored_at=datetime(2026, 10, 31, 9, 0, tzinfo=UTC),
    )
    client.force_login(make_data_scientist("Data One"))
    response = client.get(reverse("training:models"))
    for term, value in (("Rounds", "5"), ("Batch size", "128")):
        assertContains(response, f"<dt>{term}</dt><dd>{value}</dd>", html=True)


@pytest.mark.usefixtures("data_scientist")
def test_the_training_runs_page_lists_no_final_model(
    client: Client, final_models_dir: Path
) -> None:
    response = client.get(reverse("training:runs"))
    assertNotContains(response, "for-sale")
    assertContains(response, f'href="{reverse("training:models")}"')


def answering(
    monkeypatch: pytest.MonkeyPatch,
    answer: dict[str, object],
    listing: dict[str, object] | None = None,
) -> None:
    """`flwr run` and `flwr ls` answering as Flower's JSON output does."""

    def run(command: list[str], **kwargs: object) -> "subprocess.CompletedProcess[str]":
        said = (
            (listing or {"success": True, "runs": []}) if command[1] == "ls" else answer
        )
        return subprocess.CompletedProcess(command, 0, json.dumps(said), "")

    monkeypatch.setattr(subprocess, "run", run)


@pytest.fixture(autouse=True)
def superlink(monkeypatch: pytest.MonkeyPatch) -> None:
    """No page here reaches a real SuperLink: one that knows no runs yet."""
    answering(monkeypatch, {"success": True, "run-id": "7"})


RUNNING = {
    "run-id": "7",
    "status": "running",
    "status-details": "N/A",
    "elapsed": 61.0,
    "pending-at": "2026-10-30 14:01:00Z",
    "starting-at": "2026-10-30 14:01:30Z",
    "running-at": "2026-10-30 14:02:00Z",
    "finished-at": "N/A",
}


@pytest.mark.usefixtures("data_scientist")
def test_the_page_shows_each_training_runs_status(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    answering(monkeypatch, {}, {"success": True, "runs": [RUNNING]})
    response = client.get(reverse("training:runs"))
    for cell in (
        '<td data-label="Run">7</td>',
        '<td data-label="Status" class="no-wrap"><strong>Running</strong></td>',
        '<td data-label="Since" class="no-wrap">30 Oct 2026, 15:02</td>',
        '<td data-label="Elapsed" class="no-wrap">0:01:01</td>',
        '<td data-label="Details">—</td>',
    ):
        assertContains(response, cell, html=True)
    assertContains(response, "reload the page")


@pytest.mark.usefixtures("data_scientist")
def test_a_run_in_which_no_hospital_trained_says_so_in_its_details(
    client: Client, monkeypatch: pytest.MonkeyPatch, final_models_dir: Path
) -> None:
    no_model_marker_path(final_models_dir, 7).touch()
    answering(monkeypatch, {}, {"success": True, "runs": [RUNNING]})
    response = client.get(reverse("training:runs"))
    assertContains(
        response,
        '<td data-label="Details">no hospital trained: no final model kept</td>',
        html=True,
    )


@pytest.mark.usefixtures("data_scientist")
def test_without_the_superlink_the_page_says_the_statuses_are_unknown(
    client: Client, monkeypatch: pytest.MonkeyPatch, final_models_dir: Path
) -> None:
    answering(
        monkeypatch,
        {},
        {"success": False, "error-message": "Connection to 127.0.0.1:9093 unavailable"},
    )
    response = client.get(reverse("training:runs"))
    assertContains(response, "the training runs&#x27; statuses are unknown")
    assertNotContains(response, "127.0.0.1")
    # The final models still show, and can be released: releasing needs no SuperLink.
    response = client.get(reverse("training:models"))
    assertContains(response, 'action="/training/models/7/release/"')


@pytest.mark.usefixtures("data_scientist")
def test_a_submission_without_an_answer_points_to_the_training_runs(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(command: list[str], **kwargs: object) -> "subprocess.CompletedProcess[str]":
        if command[1] == "ls":
            return subprocess.CompletedProcess(
                command, 0, json.dumps({"success": True, "runs": []}), ""
            )
        raise subprocess.TimeoutExpired(command, 20)

    monkeypatch.setattr(subprocess, "run", run)
    response = client.post(reverse("training:runs"), SubmitRunForm.defaults())
    assertContains(response, "check the training runs below before submitting again")


@pytest.fixture
def data_scientist(client: Client) -> None:
    client.force_login(make_data_scientist("Data One"))


@pytest.mark.usefixtures("data_scientist")
def test_submitting_a_run_redirects_to_the_final_models(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    answering(monkeypatch, {"success": True, "run-id": "7"})
    response = client.post(reverse("training:runs"), SubmitRunForm.defaults())
    assertRedirects(response, reverse("training:runs"))
    assert [str(message) for message in get_messages(response.wsgi_request)] == [
        (
            "Training run 7 submitted. Its final model appears on Final models when"
            " the run finishes."
        )
    ]


@pytest.mark.usefixtures("data_scientist")
def test_a_refused_run_says_why(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    answering(monkeypatch, {"success": False, "error-message": "unavailable"})
    response = client.post(reverse("training:runs"), SubmitRunForm.defaults())
    assert response.status_code == 200
    errors = response.context["form"].errors.as_data()["__all__"]
    assert [error.code for error in errors] == ["superlink_refused"]
    assertContains(response, "The SuperLink refused the run: unavailable")


@pytest.mark.usefixtures("data_scientist")
def test_a_run_without_an_answer_shows_no_server_paths(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(command: list[str], **kwargs: object) -> "subprocess.CompletedProcess[str]":
        if command[1] == "ls":
            return subprocess.CompletedProcess(
                command, 0, json.dumps({"success": True, "runs": []}), ""
            )
        return subprocess.CompletedProcess(command, 1, "", "/srv/flwr-home/config.toml")

    monkeypatch.setattr(subprocess, "run", run)
    response = client.post(reverse("training:runs"), SubmitRunForm.defaults())
    assertContains(response, "The SuperLink refused the run: it gave no answer")
    assertNotContains(response, "/srv/flwr-home")


def test_every_offered_parameter_is_kept_with_the_final_model() -> None:
    from ml.startup.final_models import TRAINING_PARAMETERS

    for name in SubmitRunForm.base_fields:
        assert name.replace("_", "-") in TRAINING_PARAMETERS


@pytest.mark.usefixtures("data_scientist")
def test_the_form_starts_at_the_apps_own_run_configuration(client: Client) -> None:
    response = client.get(reverse("training:runs"))
    assertContains(response, 'name="batch_size" value="64"')


@pytest.mark.usefixtures("data_scientist")
def test_only_a_run_in_progress_offers_stop(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    completed = {**RUNNING, "run-id": "6", "status": "finished:completed"}
    answering(monkeypatch, {}, {"success": True, "runs": [RUNNING, completed]})
    response = client.get(reverse("training:runs"))
    assertContains(response, 'action="/training/runs/7/stop/"')
    assertContains(response, 'aria-label="Stop run 7"')
    assertNotContains(response, 'action="/training/runs/6/stop/"')


@pytest.mark.usefixtures("data_scientist")
def test_stopping_a_run_returns_to_the_training_runs(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    answering(monkeypatch, {"success": True, "run-id": "7"})
    response = client.post(reverse("training:stop", kwargs={"run_id": 7}))
    assertRedirects(response, reverse("training:runs"))
    assert [str(message) for message in get_messages(response.wsgi_request)] == [
        "Training run 7 stopped."
    ]


@pytest.mark.usefixtures("data_scientist")
def test_a_refused_stop_says_why(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    answering(monkeypatch, {"success": False, "error-message": "no such run"})
    response = client.post(reverse("training:stop", kwargs={"run_id": 7}))
    assertRedirects(response, reverse("training:runs"))
    assert [str(message) for message in get_messages(response.wsgi_request)] == [
        "The SuperLink did not stop training run 7: no such run"
    ]


@pytest.mark.usefixtures("data_scientist")
def test_without_the_superlink_the_page_offers_no_submission(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    answering(monkeypatch, {}, {"success": False, "error-message": "unavailable"})
    response = client.get(reverse("training:runs"))
    assert response.context["submits"] is False
    assertNotContains(response, 'name="batch_size"')
    assertContains(
        response,
        "Submitting and stopping come back when the SuperLink answers.",
    )


@pytest.mark.usefixtures("data_scientist")
def test_an_error_summary_takes_focus(client: Client) -> None:
    response = client.post(
        reverse("training:runs"), {**SubmitRunForm.defaults(), "batch_size": 16}
    )
    assertContains(response, 'tabindex="-1" autofocus')


@pytest.mark.usefixtures("data_scientist")
def test_each_cell_names_its_column_for_narrow_screens(
    client: Client, monkeypatch: pytest.MonkeyPatch, final_models_dir: Path
) -> None:
    answering(monkeypatch, {}, {"success": True, "runs": [RUNNING]})
    response = client.get(reverse("training:runs"))
    assertContains(response, '<td data-label="Run">7</td>', html=True)


def test_a_file_not_named_after_a_run_is_no_final_model(
    final_models_dir: Path,
) -> None:
    from web.startup.training.final_models import final_models

    (final_models_dir / "7.pt").rename(final_models_dir / "run123.pt")
    assert final_models(final_models_dir) == []


@pytest.mark.usefixtures("data_scientist")
def test_the_runs_section_does_not_repeat_the_page_title(client: Client) -> None:
    """Flower calls every training run a run."""
    response = client.get(reverse("training:runs"))
    assertContains(response, "<h2>Runs</h2>", html=True)
    assertNotContains(response, "<h2>Training runs</h2>", html=True)


@pytest.mark.usefixtures("data_scientist")
def test_a_final_model_not_released_offers_release(
    client: Client, final_models_dir: Path
) -> None:
    response = client.get(reverse("training:models"))
    assertContains(response, "<p>Not released</p>", html=True)
    assertContains(response, 'action="/training/models/7/release/"')
    assertContains(response, 'aria-label="Release final model of run 7"')


@pytest.mark.usefixtures("data_scientist")
def test_releasing_a_final_model_returns_and_offers_it_no_more(
    client: Client, final_models_dir: Path
) -> None:
    response = client.post(reverse("training:release", kwargs={"run_id": "7"}))
    assertRedirects(response, reverse("training:models"))
    assert [str(message) for message in get_messages(response.wsgi_request)] == [
        "Final model of run 7 released: recipient hospitals may fetch it."
    ]
    page = client.get(reverse("training:models"))
    assertContains(page, "<p>Released, not fetched yet</p>", html=True)
    assertNotContains(page, 'action="/training/models/7/release/"')


@pytest.mark.usefixtures("data_scientist")
def test_a_run_without_a_final_model_cannot_be_released(
    client: Client, final_models_dir: Path
) -> None:
    response = client.post(reverse("training:release", kwargs={"run_id": "9"}))
    assert response.status_code == 404


def test_only_the_data_scientist_releases(
    client: Client, final_models_dir: Path
) -> None:
    url = reverse("training:release", kwargs={"run_id": "7"})
    response = client.post(url)
    assertRedirects(response, f"{reverse('login')}?next={url}")
