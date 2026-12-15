"""A web app's primary colour is one of the Pico themes the checkout vendors
(web/shared/static/css/vendor/), so the demo's PRIMARY_COLOUR cannot name a
stylesheet that is not there."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.subprocess
def test_a_colour_without_a_vendored_pico_theme_is_refused() -> None:
    """A colour with no stylesheet would leave every page of the web app
    unstyled. Pass: loading the hospital's settings with PRIMARY_COLOUR=chartreuse
    fails and the error names PRIMARY_COLOUR."""
    result = subprocess.run(
        [sys.executable, "-c", "from django.conf import settings; settings.DEBUG"],
        check=False,
        cwd=ROOT,
        env={
            **{
                name: value
                for name, value in os.environ.items()
                if name not in {"DJANGO_SETTINGS_MODULE", "DATA_DIR"}
            },
            "DJANGO_SETTINGS_MODULE": "web.hospital.settings",
            "PRIMARY_COLOUR": "chartreuse",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "PRIMARY_COLOUR" in result.stderr
