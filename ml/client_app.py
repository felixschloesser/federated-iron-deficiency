"""The ClientApp: each hospital trains and evaluates the model on its own
cohort."""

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

from ml import training, validation
from ml.cohort import MIN_PAST_PATIENTS
from ml.dataset import cohorts
from ml.final_model import Net
from ml.training_cohort import (
    TrainingCohortUnavailable,
    budget_directory,
    read_training_cohort,
)

app = ClientApp()

simulated: list[pd.DataFrame] | None = None  # Cached across calls in a simulation
# The key under which a run's state records which training cohort it read, and
# the runs its lab records allow.
TRAINING_COHORT = "training-cohort"
# The key under which a run's state counts the rounds this hospital trained.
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
        digest, rows, runs = read_training_cohort(
            Path(str(context.node_config["data-path"])),
            None if noted is None else str(noted["sha256"]),
        )
        context.state[TRAINING_COHORT] = ConfigRecord({"sha256": digest, "runs": runs})
        return large_enough(rows)

    # Simulation Runtime: download the cohorts once, split by hospital.
    global simulated
    if simulated is None:
        simulated = cohorts()
    return large_enough(simulated[int(context.node_config["partition-id"])])


def large_enough(cohort: pd.DataFrame) -> pd.DataFrame:
    """The cohort, if it is large enough to train on. A hospital may provide a
    smaller one to validate released models on, as AZ Diest does; the startup's
    code then takes no part in the run there, in training or in evaluation, so
    nothing computed from so few past patients leaves."""
    if len(cohort) < MIN_PAST_PATIENTS:
        raise TrainingCohortUnavailable(
            f"The cohort holds {len(cohort)} past patients, fewer than the"
            f" {MIN_PAST_PATIENTS} a training cohort needs."
        )
    return cohort


def no_training_cohort(msg: Message, error: TrainingCohortUnavailable) -> Message:
    """Reply that this hospital takes no part in the round. Its laboratory
    director has not provided a training cohort, provided one too small to train
    on, or withdrew or replaced it during the run: an expected situation, not a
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
    (ml/training.py). Runs on the CPU: for a network this small a GPU is slower."""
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
    counted = context.state.config_records.get(ROUNDS_TRAINED)
    trained = 0 if counted is None else int(str(counted["rounds"]))
    try:
        noise = training.run_noise(
            batches=len(trainloader),
            epochs=epochs,
            rounds=int(context.run_config["num-server-rounds"]),
            trained=trained,
        )
        # At a hospital, its privacy budget's ledger lies beside the training
        # cohort; a simulation has no hospital to keep one.
        if "data-path" in context.node_config:
            read = context.state.config_records[TRAINING_COHORT]
            training.charge(
                budget_directory(Path(str(context.node_config["data-path"]))),
                context.run_id,
                str(read["sha256"]),
                int(str(read["runs"])),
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


@app.evaluate()
def evaluate(msg: Message, context: Context) -> Message:
    """Evaluate the global model on the validation split of this node's cohort."""
    model = Net()
    model.load_state_dict(msg.content.array_records["arrays"].to_torch_state_dict())
    batch_size = int(context.run_config["batch-size"])
    try:
        cohort = load_cohort(context)
    except TrainingCohortUnavailable as error:
        return no_training_cohort(msg, error)
    valloader = validation.load_data(cohort, batch_size).validation
    evaluation = validation.evaluate(model, valloader)
    metric_record = MetricRecord(
        {
            "eval_loss": evaluation.loss,
            "eval_auroc": evaluation.auroc,
            "num-examples": training.dataset_size(valloader),
        }
    )
    content = RecordDict({"metrics": metric_record})
    return Message(content=content, reply_to=msg)
