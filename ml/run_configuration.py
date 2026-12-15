"""The default run configuration: the values pyproject.toml sets under
[tool.flwr.app.config], read from the repository the code runs in. The startup
form starts from them and the analysis scripts simulate runs with them, so the
two read one file the one way."""

import tomllib
from pathlib import Path
from typing import Any

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"


def default_run_configuration() -> dict[str, Any]:
    """The run configuration by its keys (`num-server-rounds`, ...)."""
    config: dict[str, Any] = tomllib.loads(PYPROJECT.read_text())["tool"]["flwr"][
        "app"
    ]["config"]
    return config
