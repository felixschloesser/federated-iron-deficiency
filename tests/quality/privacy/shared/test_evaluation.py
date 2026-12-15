"""Whether a hospital tells the startup how its model does on the hospital's own
rows (the report's R2: L4 and I5)."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]

# Importing Flower raises a deprecation warning of Click's, which this suite
# would report as an error, so the request is made in a process of its own.
ASK_TO_EVALUATE = """
import time
from flwr.app import ArrayRecord, ConfigRecord, Context, Message, Metadata, RecordDict
from ml.hospital import client_app
from ml.shared.final_model import Net

message = Message(
    content=RecordDict({"arrays": ArrayRecord(Net().state_dict()),
                        "config": ConfigRecord({})}),
    metadata=Metadata(run_id=1, message_id="asked", src_node_id=0, dst_node_id=1,
                      reply_to_message_id="", group_id="", created_at=time.time(),
                      ttl=3600.0, message_type="evaluate"))
context = Context(run_id=1, node_id=1, node_config={}, state=RecordDict(), run_config={})
try:
    client_app.app(message, context)
    print("ANSWERED")
except ValueError as error:
    print("REFUSED " + str(error))
"""


@pytest.mark.subprocess
def test_a_hospital_answers_no_request_to_evaluate() -> None:
    """Threats L4 and I5 (R2). Pass: asked to evaluate a model, the startup's
    code at a hospital has no evaluation to run, so Flower refuses the request and
    nothing computed from the hospital's rows leaves; the startup evaluates on
    public data instead (features/evaluation_on_public_data.feature)."""
    result = subprocess.run(
        [sys.executable, "-c", ASK_TO_EVALUATE],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "REFUSED" in result.stdout, result.stdout + result.stderr
    assert "No evaluate function" in result.stdout
