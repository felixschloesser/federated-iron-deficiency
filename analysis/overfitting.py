"""Should the hospitals train longer? What more local epochs or more rounds do
to the model and to how much it overfits.

Per setting, for the large, medium and small hospital: the federated model's
AUROC on the validation and on the test split, and the gap between the
validation loss and the training loss of the hospital's last update, both
without dropout. A gap near 0 means no overfitting. Membership inference grows
with that gap (Yeom et al. 2018; analysis/membership.py shows it at 50 epochs),
but a small gap does not rule it out: models with the same gap can differ a
hundredfold in what they leak (Carlini et al. 2022).

Every setting trains without the noise per record, as before the fix, but for
the last row, which is the product. Mean over 5 seeds."""

import numpy as np
import torch
from torch.utils.data import DataLoader

from analysis.simulation import rounds
from ml.shared.dataset import cohorts
from ml.shared.validation import evaluate, load_data

# Local epochs and rounds; the first is the default configuration.
SETTINGS = ((1, 3), (1, 10), (1, 30), (5, 3), (5, 10), (20, 3), (50, 3))
SEEDS = range(5)


def main() -> None:
    all_cohorts = cohorts()
    splits = [load_data(cohort) for cohort in all_cohorts]
    training = [DataLoader(split.train.dataset, batch_size=256) for split in splits]
    print(
        f"{'epochs':>6} {'rounds':>6} {'noise':<5} | validation AUROC (L, M, S)"
        " | test AUROC (L, M, S)  | loss gap (L, M, S)"
    )
    for epochs, number, noisy in (
        *((epochs, number, False) for epochs, number in SETTINGS),
        (*SETTINGS[0], True),
    ):
        rows = []
        for seed in SEEDS:
            randomness = torch.Generator().manual_seed(seed) if noisy else None
            *_, last = rounds(
                all_cohorts, seed, randomness, epochs=epochs, number=number
            )
            rows.append(
                [
                    [
                        evaluate(last.average, split.validation).auroc
                        for split in splits
                    ],
                    [evaluate(last.average, split.test).auroc for split in splits],
                    [
                        evaluate(update, split.validation).loss
                        - evaluate(update, train).loss
                        for update, split, train in zip(
                            last.updates, splits, training, strict=True
                        )
                    ],
                ]
            )
        validation, test, gap = np.array(rows).mean(axis=0)
        print(
            f"{epochs:>6} {number:>6} {'yes' if noisy else 'no':<5}"
            f" | {', '.join(f'{value:.3f}' for value in validation):<26}"
            f" | {', '.join(f'{value:.3f}' for value in test):<21}"
            f" | {', '.join(f'{value:+.3f}' for value in gap)}"
        )


if __name__ == "__main__":
    main()
