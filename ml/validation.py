"""Split a cohort into training, validation and test rows, standardize it, and
evaluate a model on a split. Training and validation both use this module, so
they always split a cohort the same way."""

from typing import NamedTuple

import numpy as np
import numpy.typing as npt
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import train_test_split
from torch import nn
from torch.utils.data import DataLoader, Dataset

from ml.cohort import FEATURES, REFERENCE
from ml.final_model import Net

SEED = 42


Batch = tuple[torch.Tensor, torch.Tensor]


Loader = DataLoader[Batch]


class TabularDataset(Dataset[Batch]):
    """A float32 feature matrix and float32 binary labels."""

    def __init__(
        self, features: npt.NDArray[np.float32], labels: npt.NDArray[np.float32]
    ) -> None:
        self.features = torch.from_numpy(features)
        self.labels = torch.from_numpy(labels)

    def __len__(self) -> int:
        return len(self.labels)

    def __getitem__(self, index: int) -> Batch:
        return self.features[index], self.labels[index]


class Splits[Part](NamedTuple):
    """A cohort's training, validation and test rows, split 64/16/20."""

    train: Part
    validation: Part
    test: Part


class Evaluation(NamedTuple):
    """A model's results on one split: mean BCE loss, AUROC, and each row's
    probability next to its label."""

    loss: float
    auroc: float
    probabilities: npt.NDArray[np.float32]
    labels: npt.NDArray[np.float32]


def _split_frames(dataframe: pd.DataFrame, seed: int) -> Splits[pd.DataFrame]:
    # Stratified on the binary label, so every split holds both classes.
    train_df, test_df = train_test_split(
        dataframe,
        test_size=0.20,
        stratify=dataframe["iron_deficient"],
        random_state=seed,
    )
    train_df, val_df = train_test_split(
        train_df,
        test_size=0.20,
        stratify=train_df["iron_deficient"],
        random_state=seed,
    )
    return Splits(train_df, val_df, test_df)


def standardization() -> tuple[pd.Series, pd.Series]:
    """The mean and std every hospital standardizes the features with: fixed
    reference values, the same everywhere, so that no record changes how
    another is read (ml.cohort.REFERENCE)."""
    return (
        pd.Series({var: REFERENCE[var][0] for var in FEATURES}),
        pd.Series({var: REFERENCE[var][1] for var in FEATURES}),
    )


def _dataset(frame: pd.DataFrame) -> TabularDataset:
    """A labelled frame's rows, standardized as every cohort is."""
    mean, std = standardization()
    # copy=True: pandas 3 may return a read-only view, which torch.from_numpy warns about.
    features = ((frame[FEATURES] - mean) / std).to_numpy(dtype=np.float32, copy=True)
    labels = frame["iron_deficient"].to_numpy(dtype=np.float32, copy=True)
    return TabularDataset(features, labels)


def _split_cohort(dataframe: pd.DataFrame, seed: int) -> Splits[TabularDataset]:
    return Splits(*(_dataset(frame) for frame in _split_frames(dataframe, seed)))


def load_data(
    cohort: pd.DataFrame,
    batch_size: int = 64,
    seed: int = SEED,
) -> Splits[Loader]:
    """A loader for each split of a cohort; only the training one shuffles. It
    also drops each epoch's last, smaller batch, so no training step averages
    fewer than `batch_size` records."""
    datasets = _split_cohort(cohort, seed)
    generator = torch.Generator().manual_seed(seed)
    return Splits(
        DataLoader(
            datasets.train,
            batch_size=batch_size,
            shuffle=True,
            generator=generator,
            drop_last=True,
        ),
        DataLoader(datasets.validation, batch_size=256),
        DataLoader(datasets.test, batch_size=256),
    )


@torch.no_grad()
def evaluate(net: nn.Module, dataloader: Loader) -> Evaluation:
    """Evaluate the model on every row of a loader."""
    net.eval()
    criterion = nn.BCEWithLogitsLoss()
    total, num_examples = 0.0, 0
    probabilities, all_labels = [], []

    for features, labels in dataloader:
        logits = net(features)
        total += criterion(logits, labels).item() * len(labels)
        num_examples += len(labels)
        probabilities.append(torch.sigmoid(logits).numpy())
        all_labels.append(labels.numpy())

    probs = np.concatenate(probabilities)
    labels = np.concatenate(all_labels)
    return Evaluation(
        total / num_examples, float(roc_auc_score(labels, probs)), probs, labels
    )


def evaluate_on(net: nn.Module, rows: pd.DataFrame) -> Evaluation:
    """Evaluate the model on every row of a labelled frame, such as the public
    data the startup evaluates each round on (ml.dataset.public_evaluation_rows)."""
    return evaluate(net, DataLoader(_dataset(rows), batch_size=256))


def _held_out(state_dict: dict[str, torch.Tensor], cohort: pd.DataFrame) -> Evaluation:
    """Evaluate the weights on the cohort's test split. No run trains on it, and
    the analyses choose their settings on the validation split (analysis/), so
    the test split is the part nothing was fitted or chosen on. The product
    itself reads the validation split nowhere."""
    net = Net()
    net.load_state_dict(state_dict)
    return evaluate(net, load_data(cohort).test)


def confusion_matrices(
    state_dict: dict[str, torch.Tensor], cohort: pd.DataFrame
) -> dict[float, dict[str, int]]:
    """The weights' confusion matrix on the cohort's test split at each distinct
    probability of that split: the points of its ROC curve, the only thresholds
    at which the counts change. A row counts as positive when its probability is
    at or above the threshold."""
    evaluation = _held_out(state_dict, cohort)
    actual = evaluation.labels == 1
    matrices = {}
    for threshold in map(float, np.unique(evaluation.probabilities)):
        predicted = evaluation.probabilities >= threshold
        matrices[threshold] = {
            "true_positives": int((predicted & actual).sum()),
            "false_negatives": int((~predicted & actual).sum()),
            "false_positives": int((predicted & ~actual).sum()),
            "true_negatives": int((~predicted & ~actual).sum()),
        }
    return matrices


def auroc(state_dict: dict[str, torch.Tensor], cohort: pd.DataFrame) -> float:
    """The weights' AUROC on the cohort's test split."""
    return _held_out(state_dict, cohort).auroc
