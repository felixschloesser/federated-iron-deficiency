"""Scenarios: the laboratory director fetches new screening models, which the
hospital's web app validates locally, stores and acknowledges
(features/hospital/fetch.feature). The startup is a stand-in."""

from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import torch
from django.test import Client
from django.urls import reverse
from pytest_bdd import given, parsers, scenarios, then, when
from pytest_django.asserts import assertContains
from pytest_django.fixtures import Settings

from ml.shared.cohort import FEATURES
from ml.shared.final_model import Net, weights_to_bytes
from tests.conftest import World
from tests.hospital.conftest import make_laboratory_director
from tests.hospital.fake_startup import FakeStartup, running
from web.shared.grpc import messages_pb2

PUBLIC_AUROC = 0.85
# The stand-in serves from its own threads.
pytestmark = pytest.mark.django_db(transaction=True)

scenarios("hospital/fetch.feature")


def offered(run_id: str, seed: int) -> messages_pb2.ScreeningModel:
    """A screening model as the startup's endpoint sends it."""
    torch.manual_seed(seed)
    return messages_pb2.ScreeningModel(
        run_id=int(run_id),
        weights=weights_to_bytes(Net().state_dict()),
        public_auroc=PUBLIC_AUROC,
    )


@pytest.fixture
def startup(settings: Settings) -> Iterator[FakeStartup]:
    fake = FakeStartup()
    with running(fake) as address:
        settings.STARTUP_ADDRESS = address
        settings.PARTY_NAME = "UZ Leuven"
        yield fake


@given("a hospital's training cohort")
def training_cohort(
    world: World, settings: Settings, tmp_path: Path, startup: FakeStartup
) -> None:
    """The training cohort the hospital's web app validates on, as its laboratory
    director provided it."""
    from ml.hospital.training_cohort import RUNS_PER_PATIENT, write_training_cohort

    rng = np.random.default_rng(0)
    frame = pd.DataFrame(rng.normal(size=(200, len(FEATURES))), columns=FEATURES)
    frame = frame.assign(iron_deficient=rng.integers(0, 2, size=200))
    settings.TRAINING_COHORT_DIR = tmp_path / "cohort"
    write_training_cohort(frame, settings.TRAINING_COHORT_DIR, RUNS_PER_PATIENT)
    settings.SCREENING_MODELS_DIR = tmp_path / "screening-models"
    settings.SCREENING_MODELS_DIR.mkdir()
    world["startup"] = startup
    world["folder"] = settings.SCREENING_MODELS_DIR


@given(parsers.parse('the startup released final model "{run_id}"'))
def released(world: World, run_id: str) -> None:
    world["startup"].offered.append(offered(run_id, seed=1))


@given(
    parsers.parse(
        'the startup released final model "{run_id}" with weights that do not fit'
        " the network"
    )
)
def released_misfit(world: World, run_id: str) -> None:
    world["startup"].offered.append(
        messages_pb2.ScreeningModel(
            run_id=int(run_id),
            weights=weights_to_bytes(Net(n_features=5).state_dict()),
            public_auroc=PUBLIC_AUROC,
        )
    )


@given(parsers.parse('the startup released final model "{run_id}" without its {part}'))
def released_without(world: World, run_id: str, part: str) -> None:
    """Every part but one, as a startup that left it out would send it."""
    full = offered(run_id, seed=1)
    world["startup"].offered.append(
        messages_pb2.ScreeningModel(
            **{
                field.name: getattr(full, field.name)
                for field in full.DESCRIPTOR.fields
                if field.name != part
            }
        )
    )


@then(parsers.parse('the hospital holds only "{name}"'))
def holds_only(world: World, name: str) -> None:
    assert [path.name for path in world["folder"].iterdir()] == [name]


@given(
    parsers.parse(
        'the startup offers screening model "{run_id}" again, with other weights'
    )
)
def offered_again(world: World, run_id: str) -> None:
    world["startup"].ignores_held = True
    world["startup"].offered[:] = [offered(run_id, seed=2)]
    world["before"] = (world["folder"] / f"{run_id}.pt").read_bytes()


@given("the startup cannot be reached")
def unreachable(settings: Settings) -> None:
    # A port nothing listens on.
    settings.STARTUP_ADDRESS = "127.0.0.1:1"


@given("the laboratory director fetched new screening models")
@when("the laboratory director fetches new screening models")
def director_fetches(world: World, client: Client) -> None:
    if "director" not in world:
        world["director"] = make_laboratory_director("Director One")
    client.force_login(world["director"])
    world["page"] = client.post(
        reverse("deployment:fetch_screening_models"), follow=True
    )


@then("the hospital holds no screening model")
def holds_none(world: World) -> None:
    assert list(world["folder"].iterdir()) == []


@then(
    parsers.parse(
        'the hospital holds "{name}" with its local validation and the AUROC on public'
        " data"
    )
)
def holds_validated(world: World, name: str) -> None:
    from web.hospital.deployment.model_files import read_screening_model

    model = read_screening_model((world["folder"] / name).read_bytes())
    assert model is not None
    assert model.local_validation
    assert model.public_auroc == PUBLIC_AUROC


@then(
    parsers.parse('the startup is told the hospital holds screening model "{run_id}"')
)
def told_held(world: World, run_id: str) -> None:
    assert world["startup"].held == [[], [int(run_id)]]
    assert world["startup"].callers == ["uz-leuven", "uz-leuven"]


@then(parsers.parse('"{name}" is unchanged'))
def unchanged(world: World, name: str) -> None:
    assert (world["folder"] / name).read_bytes() == world["before"]


@then("the page says the startup could not be reached")
def says_unreachable(world: World) -> None:
    assertContains(world["page"], "The startup could not be reached")


@given("the laboratory director has not provided a training cohort")
def no_training_cohort(settings: Settings) -> None:
    from ml.hospital.training_cohort import remove_training_cohort

    remove_training_cohort(settings.TRAINING_COHORT_DIR)


@then("the page says to provide the training cohort first")
def says_provide_first(world: World) -> None:
    assertContains(
        world["page"],
        "Provide the training cohort first: screening models are validated on it.",
    )


@then("the startup is not asked")
def startup_not_asked(world: World) -> None:
    assert world["startup"].callers == []
