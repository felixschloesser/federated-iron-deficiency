"""What the container images install, as a threat: the supply chain of the code
the hospitals run (demo/superexec.Dockerfile)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_the_superexec_image_installs_only_the_locked_files() -> None:
    """Threat: a changed package on an index reaching the image that runs the
    startup's code at every hospital. Pass: pip installs with uv.lock's hashes."""
    dockerfile = (ROOT / "demo" / "superexec.Dockerfile").read_text()
    assert "--no-hashes" not in dockerfile
    assert "--require-hashes" in dockerfile
