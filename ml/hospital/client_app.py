"""The ClientApp: each hospital trains the model on its own cohort. It has no
evaluation: the startup evaluates on public data instead
(features/evaluation_on_public_data.feature)."""

from logging import INFO
from pathlib import Path

import pandas as pd
import torch
from flwr.app import (
    ArrayRecord,
    ConfigRecord,
    Context,
    Error,
    Message,
    MetricRecord,
    RecordDict,
)
from flwr.clientapp import ClientApp
from flwr.common.logger import log

from ml.hospital import training
from ml.hospital.training_cohort import (
    TrainingCohortUnavailable,
    budget_directory,
    read_training_cohort,
)
from ml.shared import validation
from ml.shared.dataset import cohorts
from ml.shared.final_model import Net

app = ClientApp()

simulated: list[pd.DataFrame] | None = None  # Cached across calls in a simulation
# The key under which a run's state records which training cohort it read.
TRAINING_COHORT = "training-cohort"
# The key under which a simulation's state counts the rounds it trained; a
# hospital counts them in its budget folder, which a restart does not empty.
ROUNDS_TRAINED = "rounds-trained"
# The error code of a reply from a hospital without a training cohort; above
# Flower's own ErrorCode values, so it names no failure of Flower's.
NO_TRAINING_COHORT = 100
# The error code of a reply from a hospital that refuses a round: one beyond
# those the run stated, or a run beyond those its privacy budget allows.
OVER_BUDGET = 101


def load_cohort(context: Context) -> pd.DataFrame:
    """Load this node's cohort. At a hospital, that is the training cohort its
    laboratory director provided, which must stay the same for every round of a
    run."""
    # Deployment Runtime: read the training cohort and record its SHA-256 in the
    # run's state, which Flower keeps on this SuperNode between rounds.
    if "data-path" in context.node_config:
        noted = context.state.config_records.get(TRAINING_COHORT)
        digest, rows = read_training_cohort(
            Path(str(context.node_config["data-path"])),
            None if noted is None else str(noted["sha256"]),
        )
        context.state[TRAINING_COHORT] = ConfigRecord({"sha256": digest})
        return rows

    # Simulation Runtime: download the cohorts once, split by hospital.
    global simulated
    if simulated is None:
        simulated = cohorts()
    return simulated[int(context.node_config["partition-id"])]


def no_training_cohort(msg: Message, error: TrainingCohortUnavailable) -> Message:
    """Reply that this hospital takes no part in the round. Its laboratory
    director has not provided a training cohort, or withdrew or replaced it
    during the run: an expected situation, not a
    crash, so it is one log line here rather than a traceback. The ServerApp logs the reason as a failure and
    FedAvg leaves the hospital out."""
    log(INFO, "No part in this round: %s", error)
    return Message(error=Error(NO_TRAINING_COHORT, str(error)), reply_to=msg)


def config_float(msg: Message, key: str) -> float:
    """Return a float the ServerApp sent in the message's config record."""
    value = msg.content.config_records["config"][key]
    if not isinstance(value, float):
        raise TypeError(f"Config value {key!r} is not a float")
    return value


@app.train()
def train(msg: Message, context: Context) -> Message:
    """Train the global model on the training split of this node's cohort, with
    noise per record, so the update tells the startup little about any one woman
    (ml/hospital/training.py). Runs on the CPU: for a network this small a GPU is slower."""
    # Seed dropout from the run. The batches and the noise are not the run's to
    # seed: their generator takes its seed from this hospital's operating system.
    torch.manual_seed(int(context.run_config["model-seed"]))
    randomness = training.hospital_randomness()
    model = Net()
    model.load_state_dict(msg.content.array_records["arrays"].to_torch_state_dict())
    batch_size = int(context.run_config["batch-size"])
    try:
        cohort = load_cohort(context)
    except TrainingCohortUnavailable as error:
        return no_training_cohort(msg, error)
    trainloader = validation.load_data(cohort, batch_size).train
    epochs = int(context.run_config["local-epochs"])
    rounds = int(context.run_config["num-server-rounds"])
    # The training split's size is a public input of the noise: every update
    # states it (num-examples), so the guarantee is given it (training.run_noise).
    batches = len(trainloader)
    try:
        training.require_batches(batches)
        if "data-path" in context.node_config:
            # At a hospital the ledger decides, and counts the run's rounds: the
            # cohort this round read is charged lab record by lab record.
            trained = training.charge(
                budget_directory(Path(str(context.node_config["data-path"]))),
                context.run_id,
                cohort,
                rounds,
            )
        else:
            counted = context.state.config_records.get(ROUNDS_TRAINED)
            trained = 0 if counted is None else int(str(counted["rounds"]))
        noise = training.run_noise(
            batches=batches, epochs=epochs, rounds=rounds, trained=trained
        )
    except training.OverBudget as error:
        log(INFO, "No part in this round: %s", error)
        return Message(error=Error(OVER_BUDGET, str(error)), reply_to=msg)
    context.state[ROUNDS_TRAINED] = ConfigRecord({"rounds": trained + 1})
    training.train(
        model,
        trainloader,
        randomness,
        noise,
        epochs=epochs,
        lr=config_float(msg, "lr"),
        weight_decay=float(context.run_config["weight-decay"]),
    )
    model_record = ArrayRecord(model.state_dict())
    # No training loss: it would be an exact figure about the records the noise
    # is there to hide. The count stays, as FedAvg weights the hospitals by it.
    metric_record = MetricRecord({"num-examples": training.dataset_size(trainloader)})
    content = RecordDict({"arrays": model_record, "metrics": metric_record})
    return Message(content=content, reply_to=msg)
