"""What each party's code may import, read from the source without running it.

Quality attribute: isolation of the parties. The runtime side, what each web app
installs, stores and serves, is in test_party_isolation.py. Each test's
docstring states its pass/fail measure."""

import ast
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PARTIES = ("hospital", "practice", "startup")
# The parts of the Flower app any web code may import: the cohort's terms and
# the dataset's loaders.
SHARED_ML = {"ml.shared.cohort", "ml.shared.dataset"}
# A party's web code also imports, whole, the packages of the Flower app that
# serve it: the hospital's own (it writes its training cohort and runs the
# screening models it fetches), the startup's own (its final models and the
# default run configuration), and what both sides share. The practice has none.
PARTY_ML_PACKAGES = {
    "hospital": ("ml.shared", "ml.hospital"),
    "practice": (),
    "startup": ("ml.shared", "ml.startup"),
}
ANALYSER_PORT = {"web.hospital.analyser", "web.hospital.analyser.port"}


def sources(*folders: str) -> Iterator[Path]:
    for folder in folders:
        yield from sorted((ROOT / folder).rglob("*.py"))


def imports(path: Path) -> Iterator[tuple[int, str]]:
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            yield node.lineno, node.module or ""
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name


def party_of(parts: tuple[str, ...]) -> str | None:
    """The party whose folder holds a module, by path parts or dotted name:
    web/<party>/, or a folder named after the party anywhere under tests/, as the
    root conftest routes them (tests/quality/privacy/hospital/); None for shared
    code."""
    if len(parts) > 1 and parts[0] == "web" and parts[1] in PARTIES:
        return parts[1]
    if parts[:1] == ("tests",):
        return next((part for part in parts[1:] if part in PARTIES), None)
    return None


def test_no_party_imports_another_partys_code() -> None:
    """Pass: no module under web/<party>/ or a party's folder in tests/ imports
    another party's, and nothing under web/shared/ or a shared/ folder in tests/
    imports any party's."""
    found = []
    for path in sources("web", "tests"):
        rel = path.relative_to(ROOT)
        importer = party_of(rel.parts)
        # Tests outside the party and shared folders may test every party.
        if importer is None and rel.parts[0] == "tests" and "shared" not in rel.parts:
            continue
        for line, module in imports(path):
            imported = party_of(tuple(module.split(".")))
            if imported is not None and imported != importer:
                found.append(f"{rel}:{line}: imports {module}")
    assert found == []


@pytest.mark.parametrize("party", [*PARTIES, "shared"])
def test_web_code_imports_only_its_partys_part_of_the_flower_app(party: str) -> None:
    """Pass: web/<party>/ imports from ml/ only the modules of SHARED_ML and of
    the packages PARTY_ML_PACKAGES names for it (web/shared/ only SHARED_ML)."""
    packages = PARTY_ML_PACKAGES.get(party, ())
    found = [
        f"{path.relative_to(ROOT)}:{line}: imports {module}"
        for path in sources(f"web/{party}")
        for line, module in imports(path)
        if module.split(".")[0] == "ml"
        and module not in SHARED_ML
        and module.rsplit(".", 1)[0] not in packages
    ]
    assert found == []


def test_the_flower_apps_sides_do_not_import_each_other() -> None:
    """Pass: inside ml/, nothing in shared/ imports ml.hospital or ml.startup,
    hospital/ and startup/ do not import each other, and the plain ml package
    imports nothing from its subpackages."""
    sides = ("shared", "hospital", "startup")
    forbidden = {
        "shared": ("ml.hospital", "ml.startup"),
        "hospital": ("ml.startup",),
        "startup": ("ml.hospital",),
    }
    found = []
    for path in sources("ml"):
        rel = path.relative_to(ROOT)
        side = rel.parts[1] if rel.parts[1] in sides else None
        banned = forbidden[side] if side else tuple(f"ml.{name}" for name in sides)
        found += [
            f"{rel}:{line}: imports {module}"
            for line, module in imports(path)
            if any(module == name or module.startswith(f"{name}.") for name in banned)
        ]
    assert found == []


def test_the_laboratory_reaches_the_analyser_only_through_its_port() -> None:
    """The analyser is an external system to the laboratory; the demo simulates
    it. Pass: no hospital module outside web/hospital/analyser/ imports anything
    of it but port.py."""
    found = [
        f"{path.relative_to(ROOT)}:{line}: imports {module}"
        for path in sources("web/hospital")
        if "analyser" not in path.relative_to(ROOT).parts
        for line, module in imports(path)
        if module.startswith("web.hospital.analyser") and module not in ANALYSER_PORT
    ]
    assert found == []


def assigned_dict_keys(tree: ast.Module, name: str) -> list[ast.expr]:
    """The keys of the dict literal a module assigns to `name`."""
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Dict)
            and any(
                isinstance(target, ast.Name) and target.id == name
                for target in node.targets
            )
        ):
            return [key for key in node.value.keys if key is not None]
    return []


def assigned_list(tree: ast.Module, name: str) -> list[ast.expr]:
    """The elements of the list literal a module assigns to `name`."""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if isinstance(value, ast.List) and any(
            isinstance(target, ast.Name) and target.id == name for target in targets
        ):
            return list(value.elts)
    return []


def settings_of(party: str) -> ast.Module:
    return ast.parse((ROOT / "web" / party / "settings.py").read_text())


def apps_in(party: str) -> set[str]:
    folder = ROOT / "web" / party
    return {
        ".".join(config.parent.relative_to(ROOT).parts)
        for config in [*folder.glob("apps.py"), *folder.glob("*/apps.py")]
    }


@pytest.mark.parametrize("party", PARTIES)
def test_a_party_installs_its_own_apps_and_no_other_partys(party: str) -> None:
    """Pass: web/<party>/settings.py installs every app in its folder and none in
    another party's."""
    installed = {
        element.value
        for element in assigned_list(settings_of(party), "INSTALLED_APPS")
        if isinstance(element, ast.Constant) and isinstance(element.value, str)
    }
    others = set().union(*(apps_in(other) for other in PARTIES if other != party))
    assert (apps_in(party) - installed, installed & others) == (set(), set())


def test_every_role_logs_in_to_exactly_one_party() -> None:
    """Pass: each member of Role has header links in one party's settings, which
    is what makes it a role that logs in there."""
    from web.shared.accounts.roles import Role

    holders: dict[str, list[str]] = {role.name: [] for role in Role}
    for party in PARTIES:
        for key in assigned_dict_keys(settings_of(party), "NAVIGATION"):
            if isinstance(key, ast.Attribute):
                holders[key.attr].append(party)
    assert {role: held for role, held in holders.items() if len(held) != 1} == {}


def lines_of(*patterns: str) -> Iterator[tuple[str, int, str]]:
    """Each line of the files git tracks that match `patterns`: the code a
    commit holds, never a gitignored download such as sources/."""
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--", *patterns],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split("\0")
    for rel in sorted(filter(None, tracked)):
        if any(part.startswith(".") for part in Path(rel).parts):
            continue
        text = (ROOT / rel).read_text()
        for number, line in enumerate(text.splitlines(), start=1):
            yield rel, number, line


# Split so that this file does not match its own patterns.
UNSAFE = ("|sa" + "fe", "mark" + "_safe(", "csrf" + "_exempt")
SUPPRESSIONS = ("# no" + "qa", "# type" + ": ignore", "filter" + "warnings")
# The one suppression allowed (.claude/CLAUDE.md, Gates), named by its file and
# its whole line so that no other hides behind it: Opacus warns that its noise
# comes from PyTorch's generator, as the cryptographic one it asks for has no
# build for Python 3.13.
ALLOWED_SUPPRESSION = (
    "ml/hospital/training.py",
    "warnings.filter" + 'warnings("ignore", message="Secure RNG turned off")',
)


@pytest.mark.subprocess
def test_no_output_escapes_escaping_and_no_view_skips_csrf() -> None:
    """Pass: no template or module marks output safe or exempts a view from CSRF."""
    found = [
        f"{rel}:{number}: {marker}"
        for rel, number, line in lines_of("*.html", "*.py")
        for marker in UNSAFE
        if marker in line
    ]
    assert found == []


@pytest.mark.subprocess
def test_no_warning_or_type_error_is_suppressed() -> None:
    """A suppressed warning hides the condition it warns of. Pass: no module or
    config file suppresses a lint, type or Python warning, but for the one line
    of ALLOWED_SUPPRESSION."""
    found = [
        f"{rel}:{number}: {marker}"
        for rel, number, line in lines_of("*.py", "*.toml", "*.cfg", "*.ini")
        for marker in SUPPRESSIONS
        if marker in line and (rel, line.strip()) != ALLOWED_SUPPRESSION
    ]
    assert found == []
