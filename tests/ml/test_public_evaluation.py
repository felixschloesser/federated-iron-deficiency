"""Scenarios: the startup evaluates each round on public data
(features/evaluation_on_public_data.feature). The ServerApp runs a training run
with two hospitals' ClientApps on made-up training cohorts on disk and made-up
public data, through a grid that hands each message to the hospital's ClientApp
in the same process, as the SuperLink and SuperNode would.

In a process of its own: importing Flower raises a deprecation warning of
Click's, which this suite would report as an error."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.subprocess

scenarios("evaluation_on_public_data.feature")

# Runs one training run and one request to evaluate, and prints what happened,
# as JSON.
RUN = """
import json, sys, tomllib
from pathlib import Path
import pandas as pd
from flwr.app import ArrayRecord, Context, Message, RecordDict
from flwr.serverapp import Grid
from flwr.supercore.task_identity import TaskIdentity
from ml.hospital import client_app
from ml.startup import server_app
from ml.shared.cohort import FEATURES
from ml.shared.final_model import Net, model_file_path, read_final_model
from ml.startup.final_models import no_final_model_reason
from ml.hospital.training_cohort import RUNS_PER_PATIENT, write_training_cohort
from ml.shared.validation import evaluate_on

CONFIG = tomllib.loads(Path("pyproject.toml").read_text())["tool"]["flwr"]["app"]["config"]
folder = Path(sys.argv[1])
# Whether no hospital's laboratory director provided a training cohort.
untrained = sys.argv[2] == "untrained"
# What Flower's ServerApp process knows of itself, which a new message carries.
TaskIdentity.run_id, TaskIdentity.node_id, TaskIdentity.task_id = 1, 0, 0

def rows(count, step):
    return pd.DataFrame(
        {var: [float(row * step % 7) for row in range(count)] for var in FEATURES}
        | {"iron_deficient": [row % 2 for row in range(count)]}
    )

hospitals = {}
for node_id in (1, 2):
    cohort = folder / str(node_id) / "cohort"
    (cohort.parent / "budget").mkdir(parents=True)
    if not untrained:
        write_training_cohort(rows(500, node_id), cohort, RUNS_PER_PATIENT)
    hospitals[node_id] = Context(run_id=1, node_id=node_id,
                                 node_config={"data-path": str(cohort)},
                                 state=RecordDict(), run_config=dict(CONFIG))

asked = []

class Hospitals(Grid):
    def set_run(self, run):
        raise NotImplementedError
    @property
    def run(self):
        raise NotImplementedError
    def create_message(self, content, message_type, dst_node_id, group_id, ttl=None):
        raise NotImplementedError
    def get_node_ids(self):
        return list(hospitals)
    def push_messages(self, messages):
        raise NotImplementedError
    def pull_messages(self, message_ids):
        raise NotImplementedError
    def send_and_receive(self, messages, *, timeout=None):
        replies = []
        for message in messages:
            node_id = message.metadata.dst_node_id
            asked.append([message.metadata.message_type, node_id])
            replies.append(client_app.app(message, hospitals[node_id]))
        return replies

public = rows(300, 3)
kept = folder / "final-models"
kept.mkdir()
startup = Context(run_id=1, node_id=0, node_config={}, state=RecordDict(),
                  run_config=dict(CONFIG))
server_app.training_run(Hospitals(), startup, kept, public)
model = None if untrained else read_final_model(model_file_path(kept, 1))
net = Net()
if model is not None:
    net.load_state_dict(model.state_dict)

evaluate = Message(content=RecordDict({"arrays": ArrayRecord(Net().state_dict())}),
                   message_type="evaluate", dst_node_id=1)
try:
    told = client_app.app(evaluate, hospitals[1])
    refused = None
except ValueError as error:
    refused = str(error)
print("REPORT " + json.dumps({
    "rounds": CONFIG["num-server-rounds"],
    "asked": asked,
    "public_auroc": None if model is None else model.public_auroc,
    "kept": sorted(path.name for path in kept.iterdir()),
    "reason": no_final_model_reason(kept, 1),
    "auroc_on_public_data": evaluate_on(net, public).auroc,
    "evaluate_refused": refused,
}))
"""


def run_report(folder: Path, cohorts: str) -> dict[str, Any]:
    result = subprocess.run(
        [sys.executable, "-c", RUN, str(folder), cohorts],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    reports = [
        line.removeprefix("REPORT ")
        for line in result.stdout.splitlines()
        if line.startswith("REPORT ")
    ]
    assert reports, result.stderr
    told: dict[str, Any] = json.loads(reports[0])
    return told


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    return run_report(tmp_path_factory.mktemp("run"), "provided")


@pytest.fixture(scope="module")
def untrained_report(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    return run_report(tmp_path_factory.mktemp("untrained"), "untrained")


@given("two hospitals whose laboratory directors provided training cohorts")
def two_hospitals(report: dict[str, Any]) -> None:
    """The run above sets them up."""


@when("the startup asks a hospital to evaluate the global model")
def asks_to_evaluate() -> None:
    """The run above asks hospital 1 after the training run."""


@then("the startup's code at the hospital refuses, as it has no evaluation")
def refuses(report: dict[str, Any]) -> None:
    assert report["evaluate_refused"] is not None
    assert "No evaluate function" in report["evaluate_refused"]


@when(
    parsers.parse(
        "the startup runs a training run of {rounds:d} rounds with the hospitals"
    )
)
def runs(report: dict[str, Any], rounds: int) -> None:
    assert report["rounds"] == rounds


@then("it asked each hospital to train once in each round, and nothing else")
def only_trains(report: dict[str, Any]) -> None:
    asked = sorted(map(tuple, report["asked"]))
    assert asked == sorted(
        ("train", node_id) for node_id in (1, 2) for _ in range(report["rounds"])
    )


@then("it keeps the final model with the AUROC of its weights on the public data")
def keeps_public_auroc(report: dict[str, Any]) -> None:
    assert report["public_auroc"] == report["auroc_on_public_data"]


@when("the startup runs a training run in which no hospital trains")
def runs_untrained(untrained_report: dict[str, Any]) -> None:
    """The run above gives no hospital a training cohort."""


@then("it keeps no final model and records that no hospital trained")
def keeps_no_model(untrained_report: dict[str, Any]) -> None:
    assert untrained_report["public_auroc"] is None
    assert [name for name in untrained_report["kept"] if name.endswith(".pt")] == []
    assert untrained_report["reason"] == "no hospital trained: no final model kept"
