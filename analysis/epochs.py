"""What more local epochs per round do under the noise per record: the AUROC on
new patients and the loss attack on the smallest hospital, at 1 to 20 local
epochs (the report's figure on local epochs).

Each hospital derives its noise for the run as configured (ml.hospital.training.run_noise),
so more epochs bring more noise for the same budget. New patients: the public
2021–2023 women (ml.shared.dataset.public_evaluation_rows), whom no hospital trains on.
The attack is membership.py's: each woman's loss drop between the model sent and
the one received, summed over the rounds, the attacker knowing her label, from
the smallest hospital's own update or from the averaged model; members are its
training split, non-members its test split. AUC: 0.5 is guessing. Mean over
SEEDS, each with its own split.

Measured on the pinned NHANES revision (2026-12-14), local epochs 1 / 2 / 5 /
10 / 20: AUROC on new patients 0.819, 0.820, 0.819, 0.813, 0.809 (± 0.003 to
0.005); the attack from the own update 0.514, 0.515, 0.514, 0.513, 0.515, from
the average 0.500 to 0.504 (± 0.01 to 0.03). More epochs cost a little accuracy
and, under the noise, no privacy: the noise grows with them.

Run: uv run --frozen python -m analysis.epochs (a few minutes on eight cores)."""

import os
from multiprocessing import Pool

import numpy as np
import torch
from sklearn.metrics import roc_auc_score

from analysis.membership import loss_drop, rows_of
from analysis.simulation import rounds
from ml.shared.dataset import cohorts, public_evaluation_rows
from ml.shared.validation import evaluate_on, load_data

EPOCHS = (1, 2, 5, 10, 20)
SEEDS = range(10)


def measured(run: tuple[int, int]) -> tuple[float, float, float]:
    """One run at `epochs` local epochs: the final model's AUROC on new patients,
    and the attack's AUC on the smallest hospital from its own update and from
    the averaged model."""
    epochs, seed = run
    torch.set_num_threads(1)
    everyone = cohorts()
    smallest = min(range(len(everyone)), key=lambda at: len(everyone[at]))
    randomness = torch.Generator().manual_seed(seed)
    trained = list(rounds(everyone, seed, randomness, epochs=epochs, split=seed))
    new_patients = evaluate_on(trained[-1].average, public_evaluation_rows()).auroc
    splits = load_data(everyone[smallest], seed=seed)
    (inside, inside_labels), (outside, outside_labels) = (
        rows_of(splits.train),
        rows_of(splits.test),
    )
    features = torch.cat([inside, outside])
    labels = torch.cat([inside_labels, outside_labels])
    member = np.arange(len(labels)) < len(inside_labels)
    own = loss_drop(trained, smallest, features, labels).numpy()
    averaged = loss_drop(trained, None, features, labels).numpy()
    return (
        float(new_patients),
        float(roc_auc_score(member, own)),
        float(roc_auc_score(member, averaged)),
    )


def main() -> None:
    print("local epochs | AUROC on new patients | attack, own update | attack, average")
    with Pool(min(8, os.cpu_count() or 1)) as pool:
        for epochs in EPOCHS:
            results = np.array(pool.map(measured, [(epochs, seed) for seed in SEEDS]))
            cells = [
                f"{results[:, column].mean():.3f} ± {results[:, column].std():.3f}"
                for column in range(3)
            ]
            print(f"{epochs:>12} | {' | '.join(cells)}", flush=True)


if __name__ == "__main__":
    main()
