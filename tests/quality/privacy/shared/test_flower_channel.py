"""What crosses the Flower channel from a hospital to the startup (the report's
R1: L4 and D1), read from the reply the ClientApp's `train` returns, the way
test_messages.py reads the gRPC contract. Whether a hospital answers an
evaluation request is test_evaluation.py's."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]

# Importing Flower raises a deprecation warning of Click's, which this suite
# would report as an error, so the round runs in a process of its own.
TRAIN_ONE_ROUND = """
import json, sys, time, tomllib
from pathlib import Path
import pandas as pd
from flwr.app import ArrayRecord, ConfigRecord, Context, Message, Metadata, RecordDict
from ml.hospital import client_app
from ml.hospital.training_cohort import RUNS_PER_PATIENT, write_training_cohort
from ml.shared.cohort import FEATURES
from ml.shared.final_model import Net

config = tomllib.loads(Path("pyproject.toml").read_text())["tool"]["flwr"]["app"]["config"]
rows = pd.DataFrame(
    {var: [float(row % 7) for row in range(500)] for var in FEATURES}
    | {"iron_deficient": [row % 2 for row in range(500)]}
)
folder = Path(sys.argv[1]) / "cohort"
write_training_cohort(rows, folder, RUNS_PER_PATIENT)
(folder.parent / "budget").mkdir()
context = Context(run_id=1, node_id=1, node_config={"data-path": str(folder)},
                  state=RecordDict(), run_config=dict(config))
asked = Message(
    content=RecordDict({"arrays": ArrayRecord(Net().state_dict()),
                        "config": ConfigRecord({"lr": config["learning-rate"]})}),
    metadata=Metadata(run_id=1, message_id="asked", src_node_id=0, dst_node_id=1,
                      reply_to_message_id="", group_id="", created_at=time.time(),
                      ttl=3600.0, message_type="train"))
reply = client_app.train(asked, context)
print("REPORT " + json.dumps({
    "error": reply.has_error(),
    "records": sorted(reply.content),
    "arrays": sorted(reply.content.array_records["arrays"]),
    "metrics": sorted(reply.content.metric_records["metrics"]),
    "model": sorted(Net().state_dict()),
}))
"""


@pytest.mark.subprocess
def test_a_training_reply_carries_the_model_state_and_the_example_count_only(
    tmp_path: Path,
) -> None:
    """Threats L4 and D1 (R1). Pass: the reply of a hospital's `train` holds
    two records, `arrays` with the model's state and nothing else, and `metrics`
    with `num-examples` and nothing else: no loss, no count per record or per
    class, no digest of the cohort. Each is a figure about the hospital's rows
    that the noise on the weights does not cover."""
    result = subprocess.run(
        [sys.executable, "-c", TRAIN_ONE_ROUND, str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = [line for line in result.stdout.splitlines() if line.startswith("REPORT ")]
    assert lines, result.stderr
    report = json.loads(lines[0].removeprefix("REPORT "))
    assert not report["error"]
    assert report["records"] == ["arrays", "metrics"]
    assert report["arrays"] == report["model"]
    assert report["metrics"] == ["num-examples"]
