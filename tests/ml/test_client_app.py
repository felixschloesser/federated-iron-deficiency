"""What a hospital's ClientApp sends back and what it refuses, called as Flower
calls it (ml/client_app.py), on a made-up training cohort on disk.

In a process of its own: importing Flower raises a deprecation warning of
Click's, which this suite would report as an error."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]

# Runs each case on a fresh hospital and prints what came back, as JSON.
CASES = """
import json, sys, time, tomllib
from pathlib import Path
import pandas as pd
from flwr.app import ArrayRecord, ConfigRecord, Context, Message, Metadata, RecordDict
from ml import client_app
from ml.cohort import FEATURES, MIN_PAST_PATIENTS
from ml.final_model import Net
from ml.training_cohort import RUNS_PER_PATIENT, write_training_cohort

CONFIG = tomllib.loads(Path("pyproject.toml").read_text())["tool"]["flwr"]["app"]["config"]
rows = pd.DataFrame(
    {var: [float(row % 7) for row in range(MIN_PAST_PATIENTS)] for var in FEATURES}
    | {"iron_deficient": [row % 2 for row in range(MIN_PAST_PATIENTS)]}
)

def hospital(name, cohort=rows, **settings):
    folder = Path(sys.argv[1]) / name / "cohort"
    write_training_cohort(cohort, folder, RUNS_PER_PATIENT)
    (folder.parent / "budget").mkdir()
    return Context(run_id=1, node_id=1, node_config={"data-path": str(folder)},
                   state=RecordDict(), run_config=dict(CONFIG) | settings)

def asked(message_type):
    return Message(
        content=RecordDict({"arrays": ArrayRecord(Net().state_dict()),
                            "config": ConfigRecord({"lr": CONFIG["learning-rate"]})}),
        metadata=Metadata(run_id=1, message_id="asked", src_node_id=0, dst_node_id=1,
                          reply_to_message_id="", group_id="", created_at=time.time(),
                          ttl=3600.0, message_type=message_type))

def told(reply):
    if reply.has_error():
        return {"error": reply.error.code}
    return {"records": sorted(reply.content),
            "metrics": sorted(reply.content.metric_records["metrics"])}

default = hospital("default")
report = {"rounds": [told(client_app.train(asked("train"), default))
                     for _ in range(CONFIG["num-server-rounds"] + 1)],
          "evaluation": told(client_app.evaluate(asked("evaluate"), hospital("evaluated"))),
          "over_budget": client_app.OVER_BUDGET,
          "no_cohort": client_app.NO_TRAINING_COHORT}
# Each run spends half the hospital's budget: a second run trains, a third not.
report["later_runs"] = [
    told(client_app.train(asked("train"), Context(
        run_id=run_id, node_id=1, node_config=default.node_config,
        state=RecordDict(), run_config=default.run_config)))
    for run_id in (2, 3)]
small = rows.head(300)
report["small"] = {"train": told(client_app.train(asked("train"), hospital("small-train", small))),
                   "evaluate": told(client_app.evaluate(asked("evaluate"), hospital("small-evaluate", small)))}
for key, value in (("local-epochs", 10), ("num-server-rounds", 30), ("batch-size", 320)):
    report[key] = told(client_app.train(asked("train"), hospital(key, **{key: value})))
print("REPORT " + json.dumps(report))
"""


@pytest.fixture(scope="module")
def told(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    result = subprocess.run(
        [sys.executable, "-c", CASES, str(tmp_path_factory.mktemp("hospitals"))],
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
    report: dict[str, Any] = json.loads(reports[0])
    return report


@pytest.mark.subprocess
def test_the_training_reply_carries_the_weights_and_the_example_count_only(
    told: dict[str, Any],
) -> None:
    """Nothing computed from the training rows leaves beside the noised weights
    but how many they are, which FedAvg weighs the hospitals by."""
    assert told["rounds"][0] == {
        "records": ["arrays", "metrics"],
        "metrics": ["num-examples"],
    }


@pytest.mark.subprocess
@pytest.mark.parametrize("setting", ["local-epochs", "num-server-rounds", "batch-size"])
def test_a_longer_run_trains_with_more_noise_rather_than_spend_more(
    told: dict[str, Any], setting: str
) -> None:
    """The startup writes the run configuration, and longer training or larger
    batches would spend more of the privacy budget at the same noise: the
    hospital's side derives more noise instead, so the run still trains. Tried:
    ten local epochs, thirty rounds, and batches of 320."""
    assert told[setting] == told["rounds"][0]


@pytest.mark.subprocess
def test_a_third_run_at_a_hospital_is_refused(told: dict[str, Any]) -> None:
    """Each run spends half of the hospital's privacy budget of ln 10: after the
    default run, a second trains, and a third is refused."""
    second, third = told["later_runs"]
    assert second == told["rounds"][0]
    assert third == {"error": told["over_budget"]}


@pytest.mark.subprocess
def test_a_cohort_too_small_to_train_on_takes_no_part_in_the_run(
    told: dict[str, Any],
) -> None:
    """A hospital may provide a cohort of fewer than ml.cohort.MIN_PAST_PATIENTS
    to validate models on; the startup's code at that
    hospital neither trains on it nor evaluates on it, so neither the noised
    weights nor the evaluation figures of so small a cohort leave."""
    assert told["small"] == {
        "train": {"error": told["no_cohort"]},
        "evaluate": {"error": told["no_cohort"]},
    }


@pytest.mark.subprocess
def test_a_round_beyond_those_the_run_stated_is_refused(told: dict[str, Any]) -> None:
    """The budget is counted for the rounds the run configuration states, so
    the hospital trains that many and no more."""
    *stated, beyond = told["rounds"]
    assert all("error" not in reply for reply in stated)
    assert beyond == {"error": told["over_budget"]}


@pytest.mark.subprocess
@pytest.mark.privacy_issue
def test_the_evaluation_reply_carries_no_figure_computed_from_a_patients_row(
    told: dict[str, Any],
) -> None:
    """An open part of issue A (L4, D1). Each round a hospital evaluates the
    model the startup sends on its validation rows and returns the loss and the
    AUROC exactly. A model built for the purpose makes those figures say
    whether one woman is among the rows, and no noise stands in the way. Pass:
    the evaluation reply carries nothing computed from the rows but their
    count."""
    assert told["evaluation"]["metrics"] == ["num-examples"]
