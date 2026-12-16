"""Split a cohort into training, validation and test rows, standardize it, and
evaluate a model on a split. Training and validation both use this module, so
they always split a cohort the same way."""

import hashlib
from typing import NamedTuple

import numpy as np
import numpy.typing as npt
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score
from torch import nn
from torch.utils.data import DataLoader, Dataset

from ml.shared.cohort import FEATURES, REFERENCE
from ml.shared.final_model import Net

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
    """A cohort's training, validation and test rows, 64/16/20 on average."""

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


def _draw(row: npt.NDArray[np.float64], seed: int) -> float:
    """A number in [0, 1) that depends only on the record's own values and the
    seed: where the record falls among the splits."""
    digest = hashlib.sha256(seed.to_bytes(8, "big") + row.tobytes()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def row_keys(rows: pd.DataFrame) -> list[str]:
    """Each record's key in the privacy budget's ledger: the SHA-256 of its own
    values, the float64 features and the label, as `_draw` hashes them for the
    split. The ClientApp holds no identifiers, so it keys the rows it trains on,
    and the hospital's web app keys its lab records the same way. Records with
    identical values share a key, and so a budget: more cautious than counting
    them apart, which nothing could do. It lives here, not in ml.shared.cohort,
    because that module must import without numpy: the practice's image has
    none."""
    values = rows[[*FEATURES, "iron_deficient"]].to_numpy(dtype=np.float64)
    return [hashlib.sha256(row.tobytes()).hexdigest() for row in values]


def split_frames(dataframe: pd.DataFrame, seed: int) -> Splits[pd.DataFrame]:
    """Split a cohort into training, validation and test rows, keeping the
    index. Each record goes to a split by its own values, 64/16/20 on average: the
    privacy budget counts what adding or removing one record changes, so no
    record may decide where another goes, as a split drawn over the whole cohort
    would (tests/quality/privacy/shared/test_split.py)."""
    values = dataframe[[*FEATURES, "iron_deficient"]].to_numpy(dtype=np.float64)
    draws = np.array([_draw(row, seed) for row in values])
    return Splits(
        dataframe[draws < 0.64],
        dataframe[(draws >= 0.64) & (draws < 0.80)],
        dataframe[draws >= 0.80],
    )


def splits_hold_both_classes(cohort: pd.DataFrame, seed: int = SEED) -> bool:
    """Whether every split of the cohort holds iron-deficient past patients and
    others: training needs both to learn from, and validation both for its
    AUROC."""
    return all(
        frame["iron_deficient"].nunique() == 2 for frame in split_frames(cohort, seed)
    )


def standardization() -> tuple[pd.Series, pd.Series]:
    """The mean and std every hospital standardizes the features with: fixed
    reference values, the same everywhere, so that no record changes how
    another is read (ml.shared.cohort.REFERENCE)."""
    return (
        pd.Series({var: REFERENCE[var][0] for var in FEATURES}),
        pd.Series({var: REFERENCE[var][1] for var in FEATURES}),
    )


def standardized_dataset(frame: pd.DataFrame) -> TabularDataset:
    """A labelled frame's rows as a dataset, standardized with the fixed
    reference values as every cohort is."""
    mean, std = standardization()
    # copy=True: pandas 3 may return a read-only view, which torch.from_numpy warns about.
    features = ((frame[FEATURES] - mean) / std).to_numpy(dtype=np.float32, copy=True)
    labels = frame["iron_deficient"].to_numpy(dtype=np.float32, copy=True)
    return TabularDataset(features, labels)


def _split_cohort(dataframe: pd.DataFrame, seed: int) -> Splits[TabularDataset]:
    return Splits(
        *(standardized_dataset(frame) for frame in split_frames(dataframe, seed))
    )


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
    data the startup evaluates each round on (ml.shared.dataset.public_evaluation_rows)."""
    return evaluate(net, DataLoader(standardized_dataset(rows), batch_size=256))


def _held_out(
    state_dict: dict[str, torch.Tensor], cohort: pd.DataFrame
) -> tuple[Evaluation, Evaluation]:
    """Evaluate the weights on the cohort's validation and test splits. No run
    trains on either, and the analyses choose their settings on the validation
    split (analysis/): the hospital picks a threshold on the validation split and
    reports on the test split, which nothing was fitted or chosen on."""
    if not splits_hold_both_classes(cohort):
        raise ValueError(
            "A split of the cohort holds only one class, so no AUROC can be"
            " computed on it."
        )
    net = Net()
    net.load_state_dict(state_dict)
    loaders = load_data(cohort)
    return evaluate(net, loaders.validation), evaluate(net, loaders.test)


def _matrix(evaluation: Evaluation, threshold: float) -> dict[str, int]:
    """The confusion matrix of an evaluation at a threshold: a row counts as
    positive when its probability is at or above it."""
    actual = evaluation.labels == 1
    predicted = evaluation.probabilities >= threshold
    return {
        "true_positives": int((predicted & actual).sum()),
        "false_negatives": int((~predicted & actual).sum()),
        "false_positives": int((predicted & ~actual).sum()),
        "true_negatives": int((~predicted & ~actual).sum()),
    }


def confusion_matrices(
    state_dict: dict[str, torch.Tensor], cohort: pd.DataFrame
) -> dict[float, dict[str, dict[str, int]]]:
    """At each distinct probability of the cohort's validation split (the points
    of its ROC curve, the only thresholds at which its counts change), the
    weights' confusion matrix on the validation split and on the test split. The
    validation split's matrix picks a threshold; the test split's reports how it
    does on rows it was not picked on."""
    validation, test = _held_out(state_dict, cohort)
    return {
        threshold: {
            "validation": _matrix(validation, threshold),
            "test": _matrix(test, threshold),
        }
        for threshold in map(float, np.unique(validation.probabilities))
    }


def auroc(state_dict: dict[str, torch.Tensor], cohort: pd.DataFrame) -> float:
    """The weights' AUROC on the cohort's test split."""
    return _held_out(state_dict, cohort)[1].auroc
