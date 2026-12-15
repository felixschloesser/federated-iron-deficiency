"""The ServerApp: runs federated training with the hospitals, evaluates each
round's model on public data, and keeps the final model at the startup
(features/evaluation_on_public_data.feature)."""

import os
from collections.abc import Mapping
from datetime import UTC, datetime
from logging import INFO
from pathlib import Path

import pandas as pd
import torch
from flwr.app import ArrayRecord, ConfigRecord, Context, MetricRecord
from flwr.common.logger import log
from flwr.serverapp import Grid, ServerApp
from flwr.serverapp.strategy import FedAvg

from ml.shared.dataset import public_evaluation_rows
from ml.shared.final_model import Net
from ml.shared.validation import evaluate_on
from ml.startup.final_models import (
    NO_HOSPITAL_TRAINED,
    no_model_marker_path,
    startup_final_models,
    training_parameters,
    write_final_model,
)

app = ServerApp()


@app.main()
def main(grid: Grid, context: Context) -> None:
    """Run one training run and keep its final model in the startup's folder."""
    training_run(
        grid, context, startup_final_models(os.environ), public_data(os.environ)
    )


def public_data(environ: Mapping[str, str]) -> pd.DataFrame:
    """The public data the startup evaluates on: the extract PUBLIC_DATA_FILE
    names, which the demo's nhanes-download writes (demo/nhanes.py), or, where
    none is named, as in a simulation, the same rows read from the pinned
    NHANES file."""
    named = environ.get("PUBLIC_DATA_FILE", "")
    return pd.read_csv(named) if named else public_evaluation_rows()


def training_run(
    grid: Grid, context: Context, directory: Path | None, public: pd.DataFrame
) -> None:
    """Train with FedAvg and keep the final model in `directory` at the startup,
    or nowhere if None. No hospital stores it until the data scientist releases
    it and the hospital fetches it.

    No hospital evaluates: each round the startup evaluates the model on the
    `public` rows itself, so nothing computed from a hospital's patients but
    the noised training update reaches it."""
    num_rounds = int(context.run_config["num-server-rounds"])
    lr = float(context.run_config["learning-rate"])

    def on_public_data(server_round: int, arrays: ArrayRecord) -> MetricRecord:
        net = Net()
        net.load_state_dict(arrays.to_torch_state_dict())
        return MetricRecord({"public-auroc": evaluate_on(net, public).auroc})

    torch.manual_seed(int(context.run_config["model-seed"]))
    arrays = ArrayRecord(Net().state_dict())
    strategy = FedAvg(fraction_evaluate=0.0)
    result = strategy.start(
        grid=grid,
        initial_arrays=arrays,
        train_config=ConfigRecord({"lr": lr}),
        num_rounds=num_rounds,
        evaluate_fn=on_public_data,
    )

    # FedAvg leaves result.arrays at the untrained starting weights, and records
    # no train metrics, when no hospital's update came back in any round; those
    # weights are no screening model, however well the public AUROC reads.
    if directory is not None and not result.train_metrics_clientapp:
        no_model_marker_path(directory, context.run_id).touch()
        log(INFO, NO_HOSPITAL_TRAINED)
        return

    public_auroc = result.evaluate_metrics_serverapp[num_rounds]["public-auroc"]
    if not isinstance(public_auroc, float):
        raise TypeError(f"The AUROC on public data is no number: {public_auroc}")
    # No threshold: each hospital's follows from its director's target sensitivity.
    if directory is None:
        log(INFO, "FINAL_MODELS_DIR is not set: no final model kept.")
    else:
        write_final_model(
            directory,
            run_id=context.run_id,
            state_dict=result.arrays.to_torch_state_dict(),
            public_auroc=public_auroc,
            run_configuration=training_parameters(context.run_config),
            stored_at=datetime.now(UTC),
        )
