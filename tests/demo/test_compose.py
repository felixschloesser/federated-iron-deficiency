"""The demo as compose.yaml declares it (demo/README.md): what each service runs,
waits for and mounts. Read through `docker compose config` (tests/compose_config.py)."""

import json
import re
import subprocess
from pathlib import Path

import pytest
from django.utils.text import slugify

from ml.shared.dataset import CYCLES
from tests.compose_config import (
    HOST_FOLDERS,
    NETWORK_SERVICES,
    ROOT,
    SETUP_SERVICES,
    STARTUP_SERVICES,
    config,
    hospital_slugs,
    mounts,
    pairs,
    parties,
    party_name,
    practice_slugs,
    registered,
    service,
    setup_steps,
)

pytestmark = pytest.mark.subprocess


def test_the_demo_pairs_exactly_the_hospitals_training_knows() -> None:
    """Each hospital trains on its NHANES cycles (ml.shared.dataset.CYCLES). Pass: compose
    names each hospital's cycles once, in that order, each with a hospital and a practice
    whose web apps run."""
    assert [cycle for cycle, _, _, _ in pairs()] == list(CYCLES)
    for slug in hospital_slugs() + practice_slugs():
        assert f"{slug}-web" in config()["services"], slug


def test_every_web_app_names_its_party_and_its_folder() -> None:
    """A web app without DATA_DIR would keep its data in the image's checkout
    (.data/<party>/), outside its party's volume. Pass: every service that runs
    a party's settings names them and a DATA_DIR."""
    web_apps = {
        name: spec["environment"]
        for name, spec in config()["services"].items()
        if "DJANGO_SETTINGS_MODULE" in (spec.get("environment") or {})
    }
    assert web_apps
    for name, environment in web_apps.items():
        assert environment["DJANGO_SETTINGS_MODULE"].endswith(".settings"), name
        # The folder the party's image brings (its Dockerfile).
        assert environment.get("DATA_DIR") == "/data", name


def test_one_service_per_process_of_each_party() -> None:
    assert set(config()["services"]) == STARTUP_SERVICES | NETWORK_SERVICES | {
        "nhanes-download"
    } | {
        f"{slug}-{role}"
        for slug in hospital_slugs()
        for role in ("flower-supernode", "flower-client-app", "web", "grpc")
    } | {f"{slug}-web" for slug in practice_slugs()} | {
        f"{party}-setup" for party in parties()
    }


def test_each_party_is_set_up_by_a_job_of_its_own_before_its_servers_start() -> None:
    """A party's setup job migrates its database, seeds it from its own NHANES
    extract and registers whom it knows, on no network, then exits; its servers
    start only once it has succeeded."""
    for party in parties():
        job = service(f"{party}-setup")
        assert job["network_mode"] == "none"
        assert job.get("restart") is None
        steps = setup_steps(party)
        assert steps[0] == ["python", "manage.py", "migrate", "-v0"]
        for step in steps[1:]:
            assert step[:3] == ["python", "-m", "demo.seed"] or step[:2] == [
                "python",
                "manage.py",
            ], step
            paths = [word for word in step if word.startswith("/")]
            assert all(path.startswith("/nhanes/") for path in paths), step
        waiting = {
            name
            for name, spec in config()["services"].items()
            if f"{party}-setup" in (spec.get("depends_on") or {})
        }
        servers = {f"{party}-web", f"{party}-grpc"} & set(config()["services"])
        assert servers <= waiting
        for name in waiting:
            condition = service(name)["depends_on"][f"{party}-setup"]["condition"]
            assert condition == "service_completed_successfully", name


def test_every_service_runs_its_images_own_command() -> None:
    """No start script wraps a server: what a container runs is its command."""
    for name, spec in config()["services"].items():
        assert spec.get("entrypoint") is None, name


def test_every_image_the_demo_builds_is_built_never_pulled() -> None:
    """Pass: each service that builds its image never pulls it, so compose never
    asks a registry for an image only this checkout can make (Compose 5 tries a
    pull first and prints a "pull access denied" before it builds). Not "build":
    that rebuilds an image already there."""
    builders = {
        name: spec.get("pull_policy")
        for name, spec in config()["services"].items()
        if "build" in spec
    }
    assert builders
    assert {
        name: policy for name, policy in builders.items() if policy != "never"
    } == {}


def test_the_hospitals_web_app_writes_the_cohort_and_its_screening_models() -> None:
    """The laboratory director provides the training cohort from the web app
    (features/hospital/training_cohort.feature) and fetches screening models there,
    validated on it (features/hospital/fetch.feature): the web app writes the
    cohort folder and screening-models, through the hospital's whole volume,
    unmasked, and the startup's code writes nothing at the hospital."""
    for slug in hospital_slugs():
        name = f"{slug}-web"
        assert "tmpfs" not in service(name)
        # Its NHANES extract only its setup job reads.
        assert mounts(name) == {"/data": (f"hospitals/{slug}", False)}


def test_the_server_app_writes_final_models_where_the_startups_web_app_reads_them() -> (
    None
):
    """A ServerApp writing to a folder that is not the startup's volume loses
    each final model. Pass: the folder FINAL_MODELS_DIR names is the startup's
    final models, writable, at the path the web app and the screening-models
    endpoint read them read-only."""
    folder = service("flower-server-app")["environment"]["FINAL_MODELS_DIR"]
    assert folder == "/data/final-models"
    assert mounts("flower-server-app")[folder] == ("startup/final-models", False)
    for reader in ("startup-web", "startup-grpc"):
        assert mounts(reader)[folder] == ("startup/final-models", True), reader


def test_the_server_app_evaluates_on_the_startups_own_public_extract() -> None:
    """Without it the ServerApp would download the public data, which no
    container but nhanes-download can. Pass: PUBLIC_DATA_FILE names the
    startup's public extract, mounted read-only."""
    path = Path(service("flower-server-app")["environment"]["PUBLIC_DATA_FILE"])
    assert path.name == "public-data.csv"
    assert mounts("flower-server-app")[str(path.parent)] == (
        "bind:.demo/nhanes/startup",
        True,
    )


def test_the_startups_web_app_reads_the_final_models_and_not_the_superlinks_state() -> (
    None
):
    spec = service("startup-web")
    assert set(spec["tmpfs"]) == {"/data/superlink"}
    assert mounts("startup-web")["/data/final-models"] == ("startup/final-models", True)
    assert spec["environment"]["DJANGO_SETTINGS_MODULE"] == "web.startup.settings"
    assert spec["environment"]["DATA_DIR"] == "/data"


def test_the_proxy_routes_each_partys_name_to_its_web_app() -> None:
    for slug in parties():
        # Routing by the Host header: plain HTTP, the report's TLS left out. One
        # rule, <party>.localhost to <party>-web, so the proxy lists no party.
        conf = (ROOT / "demo" / "proxy.conf").read_text()
        (pattern,) = re.findall(r"server_name ~(\S+);", conf)
        (upstream,) = re.findall(r"proxy_pass http://(\S+);", conf)
        # nginx writes a named group (?<name>…), Python (?P<name>…).
        found = re.fullmatch(pattern.replace("(?<", "(?P<"), f"{slug}.localhost")
        assert found is not None, pattern
        assert upstream.replace("$party", found["party"]) == f"{slug}-web:8000"


def test_each_practice_knows_its_laboratories_from_rows_not_settings() -> None:
    """A practice chooses the laboratory per sample (features/practice/ordering.feature); its laboratories are
    rows add_laboratory made, not environment variables."""
    for practice in practice_slugs():
        spec = service(f"{practice}-web")
        assert "MESSAGING_ADDRESS" not in spec["environment"]


def test_the_hospital_serves_its_pages_and_its_grpc_from_containers_of_their_own() -> (
    None
):
    for slug in hospital_slugs():
        web, grpc = service(f"{slug}-web"), service(f"{slug}-grpc")
        assert "--bind=0.0.0.0:8000" in web["command"]
        assert grpc["command"][-2:] == ["grpcrunserver", "0.0.0.0:8441"]
        assert mounts(f"{slug}-grpc") == {"/data": (f"hospitals/{slug}", False)}


def test_each_web_app_knows_its_name_and_primary_colour() -> None:
    vendor = ROOT / "web/shared/static/css/vendor/pico-2.1.1"
    for slug in hospital_slugs() + practice_slugs():
        environment = service(f"{slug}-web")["environment"]
        assert party_name(slug), slug
        colour = environment["PRIMARY_COLOUR"]
        assert (vendor / f"pico.{colour}.min.css").is_file(), (slug, colour)


def test_no_practice_service_runs_on_a_timer() -> None:
    # Lab reports come only on Check for reports (tests/practice/test_grpc_client.py).
    for name, spec in config()["services"].items():
        assert "REPORT_CHECK_SECONDS" not in (spec.get("environment") or {}), name


def test_the_superlink_keeps_its_state_with_the_startup() -> None:
    # Its folder is the one the startup's setup job brings into the volume.
    waits = service("flower-superlink")["depends_on"]
    assert waits["startup-setup"]["condition"] == "service_completed_successfully"
    assert (
        "--database=/demo/startup/superlink/state.db"
        in service("flower-superlink")["command"]
    )
    assert mounts("flower-superlink")["/demo/startup/superlink"] == (
        "startup/superlink",
        False,
    )


def test_down_v_deletes_every_partys_data_and_keeps_the_host_folders() -> None:
    # One volume per party, none external, so `docker compose down -v` deletes
    # them all; the downloads stay on the host.
    volumes = config()["volumes"]
    assert set(volumes) == {"startup", *hospital_slugs(), *practice_slugs()}
    assert not any(spec.get("external") for spec in volumes.values())
    binds = {
        (name, source)
        for name in config()["services"]
        for source, _ in mounts(name).values()
        if source.startswith("bind:")
    }
    extracts = {
        (f"{slug}-setup", f"bind:.demo/nhanes/{slug}")
        for slug in hospital_slugs() + practice_slugs()
    } | {("flower-server-app", "bind:.demo/nhanes/startup")}
    assert binds == {
        ("nhanes-download", f"bind:.demo/{name}") for name in HOST_FOLDERS
    } | extracts | {("proxy", "bind:demo/proxy.conf")}
    assert service("nhanes-download")["environment"]["HF_HOME"] == "/demo/huggingface"


@pytest.mark.parametrize(
    ("demo_user", "user"), [(None, "1000:1000"), ("1234:5678", "1234:5678")]
)
def test_every_service_runs_as_the_demo_user(demo_user: str | None, user: str) -> None:
    # Every container that touches a party's volume runs as our images' app
    # user, who owns the folders each image brings into a fresh volume: none
    # needs root. Only nhanes-download writes to the host, where on Linux a bind
    # mount keeps numeric IDs: it starts as root, to hand .demo/ to DEMO_USER.
    services = config(demo_user)["services"]
    users = {
        spec.get("user")
        for name, spec in services.items()
        if name not in SETUP_SERVICES
    }
    assert users == {"1000:1000"}
    download = services["nhanes-download"]
    # .demo/'s folders are in the checkout, the cloner's: nothing hands them over.
    assert download["user"] == user
    assert download.get("entrypoint") is None
    for folder in HOST_FOLDERS:
        assert (ROOT / ".demo" / folder / ".gitkeep").is_file(), folder


def test_what_others_wait_for_says_when_it_is_ready() -> None:
    for name in [f"{slug}-web" for slug in parties()] + ["proxy"]:
        # Compose, and the container tests (`up --wait`), wait on health, not a clock.
        assert service(name)["healthcheck"]["test"][0] == "CMD", name


def test_a_server_without_pages_is_ready_when_its_port_answers() -> None:
    for name, port in (
        [(f"{slug}-grpc", 8441) for slug in hospital_slugs()]
        + [("startup-grpc", 8442), ("flower-superlink", 9092)]
        + [(f"{slug}-flower-supernode", 9094) for slug in hospital_slugs()]
    ):
        check = " ".join(service(name)["healthcheck"]["test"])
        assert f"('localhost', {port})" in check, name


def test_the_clientapp_waits_for_its_supernode_to_answer() -> None:
    for slug in hospital_slugs():
        waits = service(f"{slug}-flower-client-app")["depends_on"]
        assert waits[f"{slug}-flower-supernode"]["condition"] == "service_healthy"
        # The cohort folder its hospital's setup job brings and may provide.
        assert waits[f"{slug}-setup"]["condition"] == "service_completed_successfully"


def test_the_proxy_waits_for_every_web_app_to_answer() -> None:
    waits = service("proxy")["depends_on"]
    assert waits == {
        f"{slug}-web": waits[f"{slug}-web"]
        for slug in ["startup", *hospital_slugs(), *practice_slugs()]
    }
    assert {wait["condition"] for wait in waits.values()} == {"service_healthy"}


def test_every_long_running_service_restarts() -> None:
    # A crash stays down only for those that must exit.
    jobs = {"nhanes-download", "train"} | {f"{party}-setup" for party in parties()}
    for name, spec in config()["services"].items():
        expected = None if name in jobs else "unless-stopped"
        assert spec.get("restart") == expected, name


def test_a_web_app_is_ready_when_its_login_page_answers() -> None:
    for name in [f"{slug}-web" for slug in parties()]:
        # An open port says nothing of Django: the login page needs its settings,
        # URLconf, templates and stylesheet manifest, and urlopen fails on 4xx and 5xx.
        check = " ".join(service(name)["healthcheck"]["test"])
        assert "urllib.request.urlopen(" in check, name
        assert ":8000/login/'" in check, name


def test_each_project_runs_images_of_its_own() -> None:
    # Shared tags let another worktree's or test run's build replace the images
    # a running project uses between its build and its `up`.
    result = subprocess.run(
        ["docker", "compose", "-p", "some-project", "config", "--format", "json"],
        cwd=ROOT / "demo",
        capture_output=True,
        text=True,
        check=True,
    )
    built = {
        spec["image"]
        for spec in json.loads(result.stdout)["services"].values()
        if not spec["image"].startswith(("flwr/", "nginx:"))
    }
    assert built == {
        "some-project-nhanes-download",
        "some-project-hospital-web",
        "some-project-startup-web",
        "some-project-practice-web",
        "some-project-superexec",
    }


def test_the_startups_web_server_outwaits_a_submission() -> None:
    # A request that outlives gunicorn's worker timeout ends without the page
    # saying why; the submission gives up first.
    from web.startup.training.runs import SUBMIT_TIMEOUT_SECONDS

    command = service("startup-web")["command"]
    timeouts = [
        int(arg.split("=")[1]) for arg in command if arg.startswith("--timeout=")
    ]
    assert (timeouts or [30])[0] > SUBMIT_TIMEOUT_SECONDS  # gunicorn's default: 30


def test_a_health_check_runs_often_only_while_its_service_starts() -> None:
    # Each check starts a process in the container: every 2 s until the service
    # is up, so `up --wait` is quick, then rarely.
    checks = {
        name: spec["healthcheck"]
        for name, spec in config()["services"].items()
        if "healthcheck" in spec
    }
    assert len(checks) == 9 + 4 + 3
    for name, check in checks.items():
        assert (check["start_interval"], check["interval"]) == ("2s", "5m0s"), name


def test_the_startup_serves_its_pages_and_its_screening_models_from_containers_of_their_own() -> (
    None
):
    web, endpoint = service("startup-web"), service("startup-grpc")
    assert "--bind=0.0.0.0:8000" in web["command"]
    assert endpoint["command"][-2:] == ["grpcrunserver", "0.0.0.0:8442"]
    # Like the web app: the final models read-only, the SuperLink's state masked.
    assert mounts("startup-grpc") == mounts("startup-web")
    assert endpoint["tmpfs"] == web["tmpfs"]


def test_each_hospital_fetches_from_the_startup_by_its_name() -> None:
    for slug in hospital_slugs():
        environment = service(f"{slug}-web")["environment"]
        assert environment["STARTUP_ADDRESS"] == "startup-grpc:8442"
        # What it calls the startup as: its name's slug, its folder name.
        assert slugify(environment["PARTY_NAME"]) == slug


def test_every_hospital_knows_every_practice_by_its_name() -> None:
    """Any practice may send a sample to any hospital
    (features/practice/ordering.feature), so each hospital registers every
    practice, by the name its app calls as, whose slug is its folder name."""
    for slug in hospital_slugs():
        assert registered(slug) == [
            ["add_practice", party_name(practice)] for practice in practice_slugs()
        ]
        assert [
            slugify(party_name(practice)) for practice in practice_slugs()
        ] == practice_slugs()


def test_the_startup_knows_every_hospital_by_the_name_its_web_app_calls_as() -> None:
    """Any hospital may fetch released final models as screening models
    (features/startup/release.feature), so the startup registers every one, by
    the name its web app calls as."""
    assert registered("startup") == [
        ["add_hospital", party_name(hospital)] for hospital in hospital_slugs()
    ]


def test_each_practice_sends_to_its_own_hospital_unless_told_otherwise() -> None:
    """Every hospital's laboratory, its paired hospital's the primary one, so lab
    orders follow the hospitals' sizes by default."""
    for paired, practice in [
        (hospital, practice) for _, hospital, practice, _ in pairs()
    ]:
        commands = registered(practice)
        assert [command[1] for command in commands] == [
            party_name(hospital) for hospital in hospital_slugs()
        ]
        for command, hospital in zip(commands, hospital_slugs(), strict=True):
            assert command[2] == f"{hospital}-grpc:8441"
            assert ("--primary" in command) is (hospital == paired)


def test_every_hospital_provides_its_training_cohort_at_start() -> None:
    """Every hospital's laboratory director provided its training cohort, so all
    three train in the demo."""
    provides = {
        slug: any("--provide" in step for step in setup_steps(slug))
        for slug in hospital_slugs()
    }
    assert provides == {
        "uz-leuven": True,
        "heilig-hart-leuven": True,
        "az-diest": True,
    }
