"""The demo as compose.yaml declares it, read through `docker compose config`
(which also validates the file), for the tests of tests/demo/test_compose.py and
tests/quality/security/test_compose.py.

The party slugs are functions, not module constants: collecting the tests must
not start Docker.
"""

import json
import os
import shlex
import subprocess
from functools import cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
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


def party_name(slug: str) -> str:
    """A practice's or hospital's name, as its web app shows it and calls as."""
    environment = service(f"{slug}-web")["environment"]
    found: str = environment["PARTY_NAME"]
    return found


@cache
def hospital_slugs() -> list[str]:
    """The hospitals' slugs, in the order compose pairs them."""
    return [hospital for _, hospital, _, _ in pairs()]


@cache
def practice_slugs() -> list[str]:
    """The practices' slugs, in the order compose pairs them."""
    return [practice for _, _, practice, _ in pairs()]


def parties() -> list[str]:
    """Every party's slug: the startup, the hospitals and the practices."""
    return ["startup", *hospital_slugs(), *practice_slugs()]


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


def volume_folder(volume: str) -> str:
    """The party a named volume belongs to, as a folder name."""
    if volume == "startup":
        return "startup"
    if volume in hospital_slugs():
        return f"hospitals/{volume}"
    if volume in practice_slugs():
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
    for slug in hospital_slugs():
        if name.startswith(f"{slug}-"):
            return f"hospitals/{slug}"
    for slug in practice_slugs():
        if name.startswith(f"{slug}-"):
            return f"practices/{slug}"
    raise AssertionError(f"{name} belongs to no party")


def registered(party: str) -> list[list[str]]:
    """The manage.py commands after migrate that party's setup job runs."""
    return [step[2:] for step in setup_steps(party)[1:] if step[1] == "manage.py"]
