"""The threats the demo's compose.yaml closes: what each service may see, reach
or be reached by (tests/compose_config.py reads it through `docker compose config`)."""

import pytest

from tests.compose_config import (
    HOST_FOLDERS,
    NETWORK_SERVICES,
    SETUP_SERVICES,
    config,
    hospital_slugs,
    mounts,
    parties,
    party_folder,
    practice_slugs,
    service,
    volume_folder,
)

pytestmark = pytest.mark.subprocess


def test_each_service_mounts_only_its_own_partys_folder() -> None:
    """Threat: one party's service reading or writing another party's data
    through a shared mount. Pass: nhanes-download mounts only the host's public
    download folders; every other service mounts only its own party's volume
    and, read-only, its own NHANES extract; and every party's volume is mounted
    by some service of that party."""
    expected = ["startup"] + [volume_folder(slug) for slug in hospital_slugs()]
    expected += [volume_folder(slug) for slug in practice_slugs()]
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
    assert seen == set(expected)


def test_the_supernode_mounts_no_data() -> None:
    """Threat: a hospital's SuperNode, which carries the startup's training
    traffic, reaching hospital data. Pass: no SuperNode mounts anything."""
    for slug in hospital_slugs():
        assert mounts(f"{slug}-flower-supernode") == {}


@pytest.mark.parametrize(("http_port", "published"), [(None, "80"), ("8080", "8080")])
def test_only_the_proxy_is_published_and_only_on_localhost(
    http_port: str | None, published: str
) -> None:
    """Threat: a party's server reachable from outside the machine. Pass: with
    the default port and with DEMO_HTTP_PORT set, the only published port is the
    proxy's, on 127.0.0.1."""
    environment = {} if http_port is None else {"DEMO_HTTP_PORT": http_port}
    ports = {
        (name, port["host_ip"], port["published"])
        for name, spec in config(**environment)["services"].items()
        for port in spec.get("ports", [])
    }
    assert ports == {("proxy", "127.0.0.1", published)}


def test_the_parties_share_one_network_that_reaches_nothing_outside() -> None:
    """Zero trust: reaching a party's server grants nothing, as every call says
    whom it is from (the report's mutual TLS; in the demo, the caller's slug),
    so no boundary between parties rests on a network. Pass: every party's
    servers and the proxy share internet, an internal network; the proxy
    alone is on browser, for its published port; nhanes-download alone on
    setup; and the startup's code at each hospital on a network of its own."""
    declared = config()
    clientapps = {f"{slug}-flower-client-app" for slug in hospital_slugs()}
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
        for slug in hospital_slugs()
        for role in ("supernode", "client-app")
    }


def test_compose_gives_the_startups_code_only_the_cohort_read_only() -> None:
    """The ClientApp, the startup's code at each hospital, sees no
    database, no key and no other party's folder, so what it sends leaves only
    in the updates it sends back to the ServerApp, and it writes nothing at the
    hospital but the privacy budget's ledger: a screening model enters only
    when the hospital fetches it (features/hospital/fetch.feature).
    Pass: it mounts only its hospital's cohort, read-only, and the ledger's
    folder beside it, and shares one internal network only with its
    hospital's SuperNode."""
    for slug in hospital_slugs():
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
    assert with_debug == {f"{party}-setup" for party in parties()}
