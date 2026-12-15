"""The demo as compose.yaml declares it (demo/README.md): each party's services
see only their own party's folder; the parties share one network.

Read through `docker compose config`, which also validates the file.
"""

import json
import os
import re
import shlex
import subprocess
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from django.utils.text import slugify

from ml.shared.dataset import CYCLES

ROOT = Path(__file__).resolve().parents[3]
STARTUP_SERVICES = {
    "flower-superlink",
    "flower-server-app",
    "train",
    "startup-setup",
    "startup-web",
    "startup-grpc",
}
# Out-of-band setup (report, assumptions): nhanes-download, the one service
# that reaches the internet, sees no party's folder.
SETUP_SERVICES = {"nhanes-download"}
# What a reset keeps, on the host: the downloads and the extracts made from them.
HOST_FOLDERS = {"huggingface", "nhanes"}
# Between the browser and the parties, like the internet: it sees only names.
NETWORK_SERVICES = {"proxy"}


# Settings a person may put in .env; the tests read the file without them.
SETTINGS = ("DEMO_USER", "DEMO_HTTP_PORT")


@cache
def config(demo_user: str | None = None, **settings: str) -> dict[str, Any]:
    """The file as compose reads it, with only the given settings set."""
    environment = {k: v for k, v in os.environ.items() if k not in SETTINGS}
    if demo_user is not None:
        environment["DEMO_USER"] = demo_user
    environment.update(settings)
    result = subprocess.run(
        ["docker", "compose", "--profile", "*", "config", "--format", "json"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )
    parsed: dict[str, Any] = json.loads(result.stdout)
    return parsed


def service(name: str) -> dict[str, Any]:
    found: dict[str, Any] = config()["services"][name]
    return found


def pairs() -> list[tuple[str, str, str, int]]:
    """nhanes-download's --pair arguments, as compose.yaml writes them: each
    hospital with its NHANES cycle, its practice and the practice's patients."""
    command: list[str] = service("nhanes-download")["command"]
    return [
        (command[at + 1], command[at + 2], command[at + 3], int(command[at + 4]))
        for at, part in enumerate(command)
        if part == "--pair"
    ]


def name(slug: str) -> str:
    """A practice's or hospital's name, as its web app shows it and calls as."""
    environment = service(f"{slug}-web")["environment"]
    found: str = environment["PARTY_NAME"]
    return found


HOSPITAL_SLUGS = [hospital for _, hospital, _, _ in pairs()]
PRACTICE_SLUGS = [practice for _, _, practice, _ in pairs()]
PARTIES = ["startup", *HOSPITAL_SLUGS, *PRACTICE_SLUGS]


def setup_steps(party: str) -> list[list[str]]:
    """The commands <party>-setup runs, in order, from its one `sh -c` line."""
    command: list[str] = service(f"{party}-setup")["command"]
    assert command[:2] == ["sh", "-c"], command
    # One line: a newline a folded YAML block kept would end a command early.
    assert "\n" not in command[2], command[2]
    steps: list[list[str]] = [[]]
    for word in shlex.split(command[2]):
        if word == "&&":
            steps.append([])
        else:
            steps[-1].append(word)
    return steps


def test_the_demo_pairs_exactly_the_hospitals_training_knows() -> None:
    """Each hospital trains on its NHANES cycles (ml.shared.dataset.CYCLES). Pass: compose
    names each hospital's cycles once, in that order, each with a hospital and a practice
    whose web apps run."""
    assert [cycle for cycle, _, _, _ in pairs()] == list(CYCLES)
    for slug in HOSPITAL_SLUGS + PRACTICE_SLUGS:
        assert f"{slug}-web" in config()["services"], slug


def volume_folder(volume: str) -> str:
    """The party a named volume belongs to, as a folder name."""
    if volume == "startup":
        return "startup"
    if volume in HOSPITAL_SLUGS:
        return f"hospitals/{volume}"
    if volume in PRACTICE_SLUGS:
        return f"practices/{volume}"
    raise AssertionError(f"{volume} is no party's volume")


def mounts(name: str) -> dict[str, tuple[str, bool]]:
    """Each mount's target, with what it shows and whether read-only: a party
    volume's folder and subpath, or bind:<path in the checkout> for the host."""
    found = {}
    for volume in service(name).get("volumes", []):
        if volume["type"] == "volume":
            subpath = volume.get("volume", {}).get("subpath")
            source = volume_folder(volume["source"])
            source += f"/{subpath}" if subpath else ""
        else:
            source = f"bind:{Path(volume['source']).relative_to(ROOT)}"
        found[volume["target"]] = (source, bool(volume.get("read_only", False)))
    return found


def party_folder(name: str) -> str:
    """The folder under .demo/ of the party a service belongs to."""
    if name in STARTUP_SERVICES:
        return "startup"
    for slug in HOSPITAL_SLUGS:
        if name.startswith(f"{slug}-"):
            return f"hospitals/{slug}"
    for slug in PRACTICE_SLUGS:
        if name.startswith(f"{slug}-"):
            return f"practices/{slug}"
    raise AssertionError(f"{name} belongs to no party")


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
        for slug in HOSPITAL_SLUGS
        for role in ("flower-supernode", "flower-client-app", "web", "grpc")
    } | {f"{slug}-web" for slug in PRACTICE_SLUGS} | {
        f"{party}-setup" for party in PARTIES
    }


@pytest.mark.parametrize("party", PARTIES)
def test_each_party_is_set_up_by_a_job_of_its_own_before_its_servers_start(
    party: str,
) -> None:
    """A party's setup job migrates its database, seeds it from its own NHANES
    extract and registers whom it knows, on no network, then exits; its servers
    start only once it has succeeded."""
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


def test_each_service_mounts_only_its_own_partys_folder() -> None:
    parties = ["startup"] + [volume_folder(slug) for slug in HOSPITAL_SLUGS]
    parties += [volume_folder(slug) for slug in PRACTICE_SLUGS]
    # The public NHANES data only: no party's folder.
    assert mounts("nhanes-download") == {
        f"/demo/{name}": (f"bind:.demo/{name}", False) for name in HOST_FOLDERS
    }
    seen = set()
    for name in set(config()["services"]) - SETUP_SERVICES - NETWORK_SERVICES:
        folder = party_folder(name)
        for source, read_only in mounts(name).values():
            if source.startswith("bind:"):
                # Its own NHANES extract, read-only: no other party's.
                assert source == f"bind:.demo/nhanes/{folder.split('/')[-1]}", name
                assert read_only, name
            else:
                # Its own party's volume: `down -v` leaves no party data.
                assert source.startswith(folder), (name, source)
                seen.add(folder)
    assert seen == set(parties)


@pytest.mark.parametrize("slug", HOSPITAL_SLUGS)
def test_the_hospitals_web_app_writes_the_cohort_and_its_screening_models(
    slug: str,
) -> None:
    """The laboratory director provides the training cohort from the web app
    (features/hospital/training_cohort.feature) and fetches screening models there,
    validated on it (features/hospital/fetch.feature): the web app writes the
    cohort folder and screening-models, through the hospital's whole volume,
    unmasked, and the startup's code writes nothing at the hospital."""
    name = f"{slug}-web"
    assert "tmpfs" not in service(name)
    # Its NHANES extract only its setup job reads.
    assert mounts(name) == {"/data": (f"hospitals/{slug}", False)}


@pytest.mark.parametrize("slug", HOSPITAL_SLUGS)
def test_the_supernode_mounts_no_data(slug: str) -> None:
    assert mounts(f"{slug}-flower-supernode") == {}


@pytest.mark.parametrize(("http_port", "published"), [(None, "80"), ("8080", "8080")])
def test_only_the_proxy_is_published_and_only_on_localhost(
    http_port: str | None, published: str
) -> None:
    environment = {} if http_port is None else {"DEMO_HTTP_PORT": http_port}
    ports = {
        (name, port["host_ip"], port["published"])
        for name, spec in config(**environment)["services"].items()
        for port in spec.get("ports", [])
    }
    assert ports == {("proxy", "127.0.0.1", published)}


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


@pytest.mark.parametrize("slug", ["startup", *HOSPITAL_SLUGS, *PRACTICE_SLUGS])
def test_the_proxy_routes_each_partys_name_to_its_web_app(slug: str) -> None:
    # Routing by the Host header: plain HTTP, the report's TLS left out. One
    # rule, <party>.localhost to <party>-web, so the proxy lists no party.
    conf = (ROOT / "demo" / "proxy.conf").read_text()
    (pattern,) = re.findall(r"server_name ~(\S+);", conf)
    (upstream,) = re.findall(r"proxy_pass http://(\S+);", conf)
    # nginx writes a named group (?<name>…), Python (?P<name>…).
    found = re.fullmatch(pattern.replace("(?<", "(?P<"), f"{slug}.localhost")
    assert found is not None, pattern
    assert upstream.replace("$party", found["party"]) == f"{slug}-web:8000"


def test_the_parties_share_one_network_that_reaches_nothing_outside() -> None:
    """Zero trust: reaching a party's server grants nothing, as every call says
    whom it is from (the report's mutual TLS; in the demo, the caller's slug),
    so no boundary between parties rests on a network. Pass: every party's
    servers and the proxy share internet, an internal network; the proxy
    alone is on browser, for its published port; nhanes-download alone on
    setup; and the startup's code at each hospital on a network of its own."""
    declared = config()
    clientapps = {f"{slug}-flower-client-app" for slug in HOSPITAL_SLUGS}
    assert set(declared["networks"]) == {"setup", "internet", "browser", *clientapps}
    internal = {
        name for name, spec in declared["networks"].items() if spec.get("internal")
    }
    assert internal == {"internet", *clientapps}
    on = {
        network: {
            name
            for name, spec in declared["services"].items()
            if network in spec.get("networks", {})
        }
        for network in ("setup", "internet", "browser")
    }
    assert on["setup"] == {"nhanes-download"}
    assert on["browser"] == {"proxy"}
    servers = {
        name
        for name, spec in declared["services"].items()
        if "network_mode" not in spec
        and name != "nhanes-download"
        and not name.endswith("-flower-client-app")
    }
    assert on["internet"] == servers


@pytest.mark.parametrize("practice", PRACTICE_SLUGS)
def test_each_practice_knows_its_laboratories_from_rows_not_settings(
    practice: str,
) -> None:
    """A practice chooses the laboratory per sample (features/practice/ordering.feature); its laboratories are
    rows add_laboratory made, not environment variables."""
    spec = service(f"{practice}-web")
    assert "MESSAGING_ADDRESS" not in spec["environment"]


@pytest.mark.parametrize("slug", HOSPITAL_SLUGS)
def test_the_hospital_serves_its_pages_and_its_grpc_from_containers_of_their_own(
    slug: str,
) -> None:
    web, grpc = service(f"{slug}-web"), service(f"{slug}-grpc")
    assert "--bind=0.0.0.0:8000" in web["command"]
    assert grpc["command"][-2:] == ["grpcrunserver", "0.0.0.0:8441"]
    assert mounts(f"{slug}-grpc") == {"/data": (f"hospitals/{slug}", False)}


def test_each_web_app_knows_its_name_and_primary_colour() -> None:
    vendor = ROOT / "web/shared/static/css/vendor/pico-2.1.1"
    for slug in HOSPITAL_SLUGS + PRACTICE_SLUGS:
        environment = service(f"{slug}-web")["environment"]
        assert name(slug), slug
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
    assert set(volumes) == {"startup", *HOSPITAL_SLUGS, *PRACTICE_SLUGS}
    assert not any(spec.get("external") for spec in volumes.values())
    binds = {
        (name, source)
        for name in config()["services"]
        for source, _ in mounts(name).values()
        if source.startswith("bind:")
    }
    extracts = {
        (f"{slug}-setup", f"bind:.demo/nhanes/{slug}")
        for slug in HOSPITAL_SLUGS + PRACTICE_SLUGS
    } | {("flower-server-app", "bind:.demo/nhanes/startup")}
    assert binds == {
        ("nhanes-download", f"bind:.demo/{name}") for name in HOST_FOLDERS
    } | extracts | {("proxy", "bind:demo/proxy.conf")}
    assert service("nhanes-download")["environment"]["HF_HOME"] == "/demo/huggingface"


def test_only_containers_without_a_partys_folder_reach_the_internet() -> None:
    """Threat: a party's data leaving through a container that reaches the
    internet. Pass: the services on a network that is not internal are
    nhanes-download and the proxy, and neither mounts a party's volume."""
    declared = config()
    outside = {
        name for name, spec in declared["networks"].items() if not spec.get("internal")
    }
    reaching = {
        name
        for name, spec in declared["services"].items()
        if outside & set(spec.get("networks") or {})
    }
    assert reaching == {"nhanes-download", "proxy"}
    for name in reaching:
        assert all(source.startswith("bind:") for source, _ in mounts(name).values())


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


@pytest.mark.parametrize(
    "name",
    [f"{slug}-web" for slug in ["startup", *HOSPITAL_SLUGS, *PRACTICE_SLUGS]]
    + ["proxy"],
)
def test_what_others_wait_for_says_when_it_is_ready(name: str) -> None:
    # Compose, and the container tests (`up --wait`), wait on health, not a clock.
    assert service(name)["healthcheck"]["test"][0] == "CMD", name


@pytest.mark.parametrize(
    ("name", "port"),
    [(f"{slug}-grpc", 8441) for slug in HOSPITAL_SLUGS]
    + [("startup-grpc", 8442), ("flower-superlink", 9092)]
    + [(f"{slug}-flower-supernode", 9094) for slug in HOSPITAL_SLUGS],
)
def test_a_server_without_pages_is_ready_when_its_port_answers(
    name: str, port: int
) -> None:
    check = " ".join(service(name)["healthcheck"]["test"])
    assert f"('localhost', {port})" in check, name


@pytest.mark.parametrize("slug", HOSPITAL_SLUGS)
def test_the_clientapp_waits_for_its_supernode_to_answer(slug: str) -> None:
    waits = service(f"{slug}-flower-client-app")["depends_on"]
    assert waits[f"{slug}-flower-supernode"]["condition"] == "service_healthy"
    # The cohort folder its hospital's setup job brings and may provide.
    assert waits[f"{slug}-setup"]["condition"] == "service_completed_successfully"


def test_the_proxy_waits_for_every_web_app_to_answer() -> None:
    waits = service("proxy")["depends_on"]
    assert waits == {
        f"{slug}-web": waits[f"{slug}-web"]
        for slug in ["startup", *HOSPITAL_SLUGS, *PRACTICE_SLUGS]
    }
    assert {wait["condition"] for wait in waits.values()} == {"service_healthy"}


def test_every_long_running_service_restarts() -> None:
    # A crash stays down only for those that must exit.
    jobs = {"nhanes-download", "train"} | {f"{party}-setup" for party in PARTIES}
    for name, spec in config()["services"].items():
        expected = None if name in jobs else "unless-stopped"
        assert spec.get("restart") == expected, name


@pytest.mark.parametrize(
    "name", [f"{slug}-web" for slug in ["startup", *HOSPITAL_SLUGS, *PRACTICE_SLUGS]]
)
def test_a_web_app_is_ready_when_its_login_page_answers(name: str) -> None:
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


def test_every_flower_connection_runs_without_tls() -> None:
    """The demo admits any SuperNode: a gap, pinned so it is not mistaken for the
    report's control (the SuperLink admits only the SuperNodes whose public key
    the startup registered, over TLS). Pass: every Flower component runs with
    --insecure, and nothing else does."""
    insecure = {
        name
        for name, spec in config()["services"].items()
        if "--insecure" in (spec.get("command") or [])
    }
    assert insecure == {"flower-superlink", "flower-server-app"} | {
        f"{slug}-flower-{role}"
        for slug in HOSPITAL_SLUGS
        for role in ("supernode", "client-app")
    }


@pytest.mark.parametrize("slug", HOSPITAL_SLUGS)
def test_compose_gives_the_startups_code_only_the_cohort_read_only(
    slug: str,
) -> None:
    """The ClientApp, the startup's code at each hospital, sees no
    database, no key and no other party's folder, so what it sends leaves only
    in the updates it sends back to the ServerApp, and it writes nothing at the
    hospital but the privacy budget's ledger: a screening model enters only
    when the hospital fetches it (features/hospital/fetch.feature).
    Pass: it mounts only its hospital's cohort, read-only, and the ledger's
    folder beside it, and shares one internal network only with its
    hospital's SuperNode."""
    declared = config()
    clientapp = f"{slug}-flower-client-app"
    assert mounts(clientapp) == {
        f"/demo/hospitals/{slug}/cohort": (f"hospitals/{slug}/cohort", True),
        f"/demo/hospitals/{slug}/budget": (f"hospitals/{slug}/budget", False),
    }
    assert set(service(clientapp)["networks"]) == {clientapp}
    assert declared["networks"][clientapp]["internal"] is True
    members = {
        name
        for name, spec in declared["services"].items()
        if clientapp in spec.get("networks", {})
    }
    assert members == {clientapp, f"{slug}-flower-supernode"}


def test_no_running_service_has_debug_on() -> None:
    """Every web app runs gunicorn with DEBUG off; only the setup jobs, which
    seed the demo accounts and exit, set DJANGO_DEBUG. Pass: no other service
    sets it."""
    with_debug = {
        name
        for name, spec in config()["services"].items()
        if "DJANGO_DEBUG" in (spec.get("environment") or {})
    }
    assert with_debug == {f"{party}-setup" for party in PARTIES}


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


@pytest.mark.parametrize("slug", HOSPITAL_SLUGS)
def test_each_hospital_fetches_from_the_startup_by_its_name(slug: str) -> None:
    environment = service(f"{slug}-web")["environment"]
    assert environment["STARTUP_ADDRESS"] == "startup-grpc:8442"
    # What it calls the startup as: its name's slug, its folder name.
    assert slugify(environment["PARTY_NAME"]) == slug


def registered(party: str) -> list[list[str]]:
    """The manage.py commands after migrate that party's setup job runs."""
    return [step[2:] for step in setup_steps(party)[1:] if step[1] == "manage.py"]


@pytest.mark.parametrize("slug", HOSPITAL_SLUGS)
def test_every_hospital_knows_every_practice_by_its_name(slug: str) -> None:
    """Any practice may send a sample to any hospital
    (features/practice/ordering.feature), so each hospital registers every
    practice, by the name its app calls as, whose slug is its folder name."""
    assert registered(slug) == [
        ["add_practice", name(practice)] for practice in PRACTICE_SLUGS
    ]
    assert [slugify(name(practice)) for practice in PRACTICE_SLUGS] == PRACTICE_SLUGS


def test_the_startup_knows_every_hospital_by_the_name_its_web_app_calls_as() -> None:
    """Any hospital may fetch released final models as screening models
    (features/startup/release.feature), so the startup registers every one, by
    the name its web app calls as."""
    assert registered("startup") == [
        ["add_hospital", name(hospital)] for hospital in HOSPITAL_SLUGS
    ]


@pytest.mark.parametrize(("paired", "practice"), [(h, p) for _, h, p, _ in pairs()])
def test_each_practice_sends_to_its_own_hospital_unless_told_otherwise(
    paired: str, practice: str
) -> None:
    """Every hospital's laboratory, its paired hospital's the primary one, so lab
    orders follow the hospitals' sizes by default."""
    commands = registered(practice)
    assert [command[1] for command in commands] == [name(h) for h in HOSPITAL_SLUGS]
    for command, hospital in zip(commands, HOSPITAL_SLUGS, strict=True):
        assert command[2] == f"{hospital}-grpc:8441"
        assert ("--primary" in command) is (hospital == paired)


def test_every_hospital_provides_its_training_cohort_at_start() -> None:
    """Every hospital's laboratory director provided its training cohort, so all
    three train in the demo."""
    provides = {
        slug: any("--provide" in step for step in setup_steps(slug))
        for slug in HOSPITAL_SLUGS
    }
    assert provides == {
        "uz-leuven": True,
        "heilig-hart-leuven": True,
        "az-diest": True,
    }
