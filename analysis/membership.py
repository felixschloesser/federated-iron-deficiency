"""Membership inference by the startup, on what it receives during a run (the
report's issue A: L4 and D1).

Members are a hospital's training split, non-members its test split. The score
follows the loss attack that Carlini et al. (2022) attribute to Yeom et al.
(2018), from the central server's position (Nasr et al. 2019): how much a woman's loss drops between the model the startup sent
and the one it received, summed over the rounds.

Varied: what the hospitals train with (no noise, as before the fix; no noise
and 50 local epochs, which overfits; the noise per record of ml/hospital/training.py),
what the startup receives (the hospital's own update, or only the hospitals'
average), whether the attacker knows her label (if not, both labels are
tried), and whom it tests
(every woman, or those with the most unusual values in her hospital's cohort).

This is the weakest kind of attack: Nasr et al. train an attack model on
gradients and activations, which leak more than a loss does. A low number here
says that this attack fails, not that none would.

AUC: 0.5 is guessing. Mean ± standard error over 20 seeds, each with its own
split; a seed whose split leaves a group without members or without non-members
is left out of that group's mean.

Measured on the pinned NHANES revision (2026-12-14), the attacker receiving a
hospital's own update and knowing her label, over all its women: with the
noise each hospital derives, 0.503, 0.510 and 0.510 at the large, medium and
small hospital (0.505, 0.510 and 0.512 at the fixed noise of 1.0 before);
without noise 0.508, 0.517 and 0.518; with 50 local epochs and no noise, up to
0.698."""

import numpy as np
import numpy.typing as npt
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score
from torch import nn

from analysis.simulation import Round, rounds
from ml.shared.cohort import FEATURES
from ml.shared.dataset import CYCLES, cohorts
from ml.shared.final_model import Net
from ml.shared.validation import Loader, TabularDataset, load_data, standardization

SEEDS = range(20)
# What the hospitals train with: its name, whether with noise, the local epochs.
TRAININGS = (
    ("no noise", False, 1),
    ("no noise, 50 epochs", False, 50),
    ("noise", True, 1),
)
GROUPS = (("all", 1.0), ("10% most unusual", 0.10), ("5% most unusual", 0.05))
LOSS = nn.BCEWithLogitsLoss(reduction="none")

Scores = npt.NDArray[np.float64]


def rows_of(loader: Loader) -> tuple[torch.Tensor, torch.Tensor]:
    """A split's standardized features and its labels."""
    dataset = loader.dataset
    if not isinstance(dataset, TabularDataset):
        raise TypeError("The loader holds no TabularDataset")
    return dataset.features, dataset.labels


def unusualness(cohort: pd.DataFrame, values: torch.Tensor) -> Scores:
    """Each row's Mahalanobis distance from the cohort's mean."""
    features = cohort[FEATURES].to_numpy(dtype=np.float64)
    centred = values.numpy().astype(np.float64) - features.mean(axis=0)
    spread = np.linalg.pinv(np.cov(features.T))
    distance: Scores = np.sqrt(np.einsum("ij,jk,ik->i", centred, spread, centred))
    return distance


@torch.no_grad()
def losses(net: Net, features: torch.Tensor, labels: torch.Tensor) -> torch.Tensor:
    net.eval()
    loss: torch.Tensor = LOSS(net(features), labels)
    return loss


def loss_drop(
    run: list[Round], hospital: int | None, features: torch.Tensor, labels: torch.Tensor
) -> torch.Tensor:
    """Each row's loss drop between the model sent and the one received, summed
    over the rounds: received from `hospital`, or as the average if None."""
    drops = [
        losses(sent, features, labels)
        - losses(average if hospital is None else updates[hospital], features, labels)
        for sent, updates, average in run
    ]
    return torch.stack(drops).sum(dim=0)


def caught_at_1_percent(member: npt.NDArray[np.bool_], scores: Scores) -> float:
    """The share of members above the score only 1 in 100 non-members exceeds."""
    return float((scores[member] > np.quantile(scores[~member], 0.99)).mean())


def main() -> None:
    all_cohorts = cohorts()
    mean, std = (
        torch.tensor(part[FEATURES].values, dtype=torch.float32)
        for part in standardization()
    )
    results: dict[tuple[str, str, str, str, str], list[float]] = {}
    for training, noisy, epochs in TRAININGS:
        for seed in SEEDS:
            randomness = torch.Generator().manual_seed(seed) if noisy else None
            run = list(rounds(all_cohorts, seed, randomness, epochs=epochs, split=seed))
            for at, (cycle, cohort) in enumerate(zip(CYCLES, all_cohorts, strict=True)):
                splits = load_data(cohort, seed=seed)
                (inside, inside_labels), (outside, outside_labels) = (
                    rows_of(splits.train),
                    rows_of(splits.test),
                )
                features = torch.cat([inside, outside])
                labels = torch.cat([inside_labels, outside_labels])
                member = np.arange(len(labels)) < len(inside_labels)
                values = features * std + mean
                scores = {
                    ("own update", "knows her label"): loss_drop(
                        run, at, features, labels
                    ),
                    ("own update", "does not know it"): torch.maximum(
                        loss_drop(run, at, features, torch.zeros_like(labels)),
                        loss_drop(run, at, features, torch.ones_like(labels)),
                    ),
                    ("average only", "knows her label"): loss_drop(
                        run, None, features, labels
                    ),
                }
                distance = unusualness(cohort, values)
                for (received, attacker), score in scores.items():
                    numbers = score.numpy().astype(np.float64)
                    for group, share in GROUPS:
                        chosen = distance >= np.quantile(distance, 1 - share)
                        if member[chosen].all() or not member[chosen].any():
                            continue  # A split can leave a small group one-sided.
                        results.setdefault(
                            (training, cycle, received, attacker, group), []
                        ).append(roc_auc_score(member[chosen], numbers[chosen]))
                    results.setdefault(
                        (training, cycle, received, attacker, "caught"), []
                    ).append(caught_at_1_percent(member, numbers))

    def cell(key: tuple[str, str, str, str, str]) -> str:
        values = np.array(results[key])
        return f"{values.mean():.3f} ± {values.std(ddof=1) / np.sqrt(len(values)):.3f}"

    print(f"AUC, mean ± standard error over {len(SEEDS)} seeds")
    header = " | ".join(f"{group:<16}" for group, _ in GROUPS)
    print(
        f"{'training':<20} {'hospital':<10} {'receives':<13} {'attacker':<24}"
        f" | {header} | caught at 1% false alarms"
    )
    for training, cycle, received, attacker, group in results:
        if group != "all":
            continue
        cells = " | ".join(
            f"{cell((training, cycle, received, attacker, name)):<16}"
            for name, _ in GROUPS
        )
        caught = np.mean(results[(training, cycle, received, attacker, "caught")])
        print(
            f"{training:<20} {cycle:<10} {received:<13} {attacker:<24}"
            f" | {cells} | {caught:.3f}"
        )


if __name__ == "__main__":
    main()
