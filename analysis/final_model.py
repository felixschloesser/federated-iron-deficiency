"""Membership inference from the final model alone (the report's L4): someone
who holds a final model and a leaked lab report, such as a buyer of the model
with a practice's records.

Members are every hospital's training split, non-members every hospital's test
split. The attacker has no model from before the training and no single
hospital's update, so the score is the loss attack's (Yeom et al. 2018, as Carlini et al. 2022
describe it):
minus the woman's loss under the final model. It knows her label or not (then
the smaller of the two labels' losses).

Varied as in analysis/membership.py: no noise, no noise with 50 local epochs,
and the noise per record. AUC, mean ± standard error over 20 seeds, each with
its own split.

Measured on the pinned NHANES revision (2026-12-14), the attacker knowing her
label: 0.501 ± 0.003 without noise, 0.508 ± 0.003 with 50 local epochs, and
0.498 ± 0.003 with the noise each hospital derives (0.503 at the fixed noise of
1.0 before), each catching 0.010 at 1% false alarms: guessing."""

import numpy as np
import torch
from sklearn.metrics import roc_auc_score

from analysis.membership import (
    SEEDS,
    TRAININGS,
    caught_at_1_percent,
    losses,
    rows_of,
)
from analysis.simulation import rounds
from ml.shared.dataset import cohorts
from ml.shared.validation import load_data


def main() -> None:
    all_cohorts = cohorts()
    results: dict[tuple[str, str], list[tuple[float, float]]] = {}
    for training, noisy, epochs in TRAININGS:
        for seed in SEEDS:
            randomness = torch.Generator().manual_seed(seed) if noisy else None
            *_, last = rounds(all_cohorts, seed, randomness, epochs=epochs, split=seed)
            features: list[torch.Tensor] = []
            labels: list[torch.Tensor] = []
            member: list[bool] = []
            for cohort in all_cohorts:
                splits = load_data(cohort, seed=seed)
                for loader, is_member in ((splits.train, True), (splits.test, False)):
                    split_features, split_labels = rows_of(loader)
                    features.append(split_features)
                    labels.append(split_labels)
                    member += [is_member] * len(split_labels)
            rows, truth = torch.cat(features), torch.cat(labels)
            scores = {
                "known": -losses(last.average, rows, truth),
                "unknown": -torch.minimum(
                    losses(last.average, rows, torch.zeros_like(truth)),
                    losses(last.average, rows, torch.ones_like(truth)),
                ),
            }
            for label, score in scores.items():
                numbers = score.numpy().astype(np.float64)
                results.setdefault((training, label), []).append(
                    (
                        roc_auc_score(member, numbers),
                        caught_at_1_percent(np.array(member), numbers),
                    )
                )

    print(f"mean ± standard error over {len(SEEDS)} seeds")
    print(
        f"{'training':<20} {'label':<8} | AUC             | caught at 1% false alarms"
    )
    for (training, label), values in results.items():
        aucs, caught = np.array(values).T
        error = aucs.std(ddof=1) / np.sqrt(len(aucs))
        print(
            f"{training:<20} {label:<8}"
            f" | {aucs.mean():.3f} ± {error:.3f}   | {caught.mean():.3f}"
        )


if __name__ == "__main__":
    main()
