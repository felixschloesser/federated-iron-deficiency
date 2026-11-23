"""Does another run configuration beat the default one by more than noise?

81 configurations (learning rate, local epochs, rounds, weight decay), each
scored by 3 repeats of stratified 5-fold cross-validation on every hospital's
training and validation rows: 15 federated runs each, the repeat also seeding
the model. The test split is never read. Each fold standardizes with its own
training rows, as a hospital does. The runs train without the noise per record:
the question is the configuration's, and the noise would only blur it.

Per configuration: the AUROC pooled over the hospitals' held-out folds, its
paired difference to the default configuration with its standard error, and the
gap between held-out and training loss of the hospitals' last updates, which is
how much the configuration overfits (analysis/overfitting.py). A configuration
would be worth adopting if it beat the default by more than two standard
errors, with no hospital worse, at a mean gap of at most 0.1.

The folds share rows and 81 configurations are compared to one, so a few pass
that rule by chance."""

import copy
import functools
import itertools
import os
from multiprocessing import Pool

import numpy as np
import numpy.typing as npt
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedKFold
from torch import nn
from torch.utils.data import DataLoader

from analysis.simulation import CONFIG, averaged
from ml.cohort import FEATURES
from ml.dataset import cohorts
from ml.final_model import Net
from ml.validation import SEED, TabularDataset, _split_frames

REPEATS, FOLDS, GAP_LIMIT = 3, 5, 0.10
NAMES = ("learning rate", "local epochs", "rounds", "weight decay")
LEARNING_RATES = (0.001, 0.003, 0.01)
LOCAL_EPOCHS = (1, 3, 5)
ROUNDS = (3, 5, 10)
WEIGHT_DECAYS = (0.0, 0.001, 0.01)
DEFAULT = (
    CONFIG["learning-rate"],
    CONFIG["local-epochs"],
    CONFIG["num-server-rounds"],
    CONFIG["weight-decay"],
)
LOSS = nn.BCEWithLogitsLoss()

Configuration = tuple[float, int, int, float]
Numbers = npt.NDArray[np.float64]


@functools.cache
def development_rows() -> list[pd.DataFrame]:
    """Each hospital's training and validation rows; its test split stays out."""
    rows = []
    for cohort in cohorts():
        frames = _split_frames(cohort, SEED)
        rows.append(pd.concat([frames.train, frames.validation]).reset_index(drop=True))
    return rows


@functools.cache
def folds(repeat: int, fold: int) -> list[tuple[TabularDataset, TabularDataset]]:
    """Each hospital's training and held-out rows of one fold."""
    datasets = []
    for rows in development_rows():
        splitter = StratifiedKFold(FOLDS, shuffle=True, random_state=repeat)
        training_at, held_out_at = list(splitter.split(rows, rows["iron_deficient"]))[
            fold
        ]
        training = rows.iloc[training_at]
        mean = training[FEATURES].mean()
        std = training[FEATURES].std().replace(0, 1.0)

        def dataset(
            part: pd.DataFrame, mean: pd.Series = mean, std: pd.Series = std
        ) -> TabularDataset:
            return TabularDataset(
                ((part[FEATURES] - mean) / std).to_numpy(dtype=np.float32, copy=True),
                part["iron_deficient"].to_numpy(dtype=np.float32, copy=True),
            )

        datasets.append((dataset(training), dataset(rows.iloc[held_out_at])))
    return datasets


@torch.no_grad()
def logits(net: Net, dataset: TabularDataset) -> torch.Tensor:
    net.eval()
    output: torch.Tensor = net(dataset.features)
    return output


def scored(configuration: Configuration) -> tuple[Configuration, Numbers]:
    """Per run: the pooled AUROC, each hospital's AUROC and each hospital's gap."""
    learning_rate, epochs, number, weight_decay = configuration
    torch.set_num_threads(1)
    runs = []
    for repeat, fold in itertools.product(range(REPEATS), range(FOLDS)):
        data = folds(repeat, fold)
        examples = [len(training) for training, _ in data]
        torch.manual_seed(repeat)
        model = Net()
        updates: list[Net] = []
        for _ in range(number):
            updates = []
            for training, _ in data:
                local = copy.deepcopy(model)
                torch.manual_seed(repeat)
                batches = DataLoader(
                    training,
                    batch_size=CONFIG["batch-size"],
                    shuffle=True,
                    generator=torch.Generator().manual_seed(SEED),
                    drop_last=True,
                )
                optimiser = torch.optim.Adam(
                    local.parameters(), lr=learning_rate, weight_decay=weight_decay
                )
                local.train()
                for _ in range(epochs):
                    for features, labels in batches:
                        optimiser.zero_grad()
                        LOSS(local(features), labels).backward()
                        optimiser.step()
                updates.append(local)
            model.load_state_dict(
                averaged([update.state_dict() for update in updates], examples)
            )
        scores = [logits(model, held_out) for _, held_out in data]
        truth = [held_out.labels for _, held_out in data]
        runs.append(
            [
                roc_auc_score(torch.cat(truth).numpy(), torch.cat(scores).numpy()),
                *(
                    roc_auc_score(labels.numpy(), score.numpy())
                    for labels, score in zip(truth, scores, strict=True)
                ),
                *(
                    LOSS(logits(update, held_out), held_out.labels).item()
                    - LOSS(logits(update, training), training.labels).item()
                    for update, (training, held_out) in zip(updates, data, strict=True)
                ),
            ]
        )
    return configuration, np.array(runs)


def main() -> None:
    configurations = list(
        itertools.product(LEARNING_RATES, LOCAL_EPOCHS, ROUNDS, WEIGHT_DECAYS)
    )
    with Pool(min(8, os.cpu_count() or 1)) as pool:
        results = dict(pool.imap_unordered(scored, configurations))
    default = results[DEFAULT]
    runs = REPEATS * FOLDS
    table = []
    for configuration, scores in results.items():
        difference = scores[:, :4] - default[:, :4]
        gained = difference.mean(axis=0)
        error = difference.std(axis=0, ddof=1) / np.sqrt(runs)
        gap = scores[:, 4:].mean(axis=0)
        table.append(
            dict(zip(NAMES, configuration, strict=True))
            | {
                "AUROC": scores[:, 0].mean(),
                "gained": gained[0],
                "± error": error[0],
                "worst hospital": gained[1:].min(),
                "gap": gap.mean(),
                "worth adopting": bool(
                    gap.mean() <= GAP_LIMIT
                    and gained[0] > 2 * error[0]
                    and gained[1:].min() >= 0
                ),
            }
        )
    frame = pd.DataFrame(table)
    pd.set_option("display.width", 200, "display.float_format", "{:.3f}".format)
    is_default = (frame[list(NAMES)] == DEFAULT).all(axis=1)
    print(f"{len(frame)} configurations, {runs} runs each. The default:")
    print(frame[is_default].to_string(index=False))
    within = frame[frame["gap"] <= GAP_LIMIT]
    print(
        f"\nWithin the gap limit of {GAP_LIMIT}: {len(within)}."
        f" Worth adopting by the rule: {int(frame['worth adopting'].sum())}."
        " The best 12 within the limit:"
    )
    print(within.nlargest(12, "AUROC").to_string(index=False))
    for name in NAMES:
        print(f"\nMean over the grid by {name}:")
        print(frame.groupby(name)[["AUROC", "gap"]].mean().to_string())


if __name__ == "__main__":
    main()
