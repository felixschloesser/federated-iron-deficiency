"""Whether the model still learns under the noise per record: the AUROC on
public data (ml.dataset.public_evaluation_rows, the 2021–2023 women the
startup evaluates each round on) of each round's model, federated over the
hospitals that train, without the noise and with the noise each derives
(ml/training.py). Per round, the mean over SEEDS and the range.

Why: the noise is large against one record's clipped gradient (its spread is
the noise multiplier times the clipping length, 2.97 at the smallest
hospital) but small against a batch's summed step, so the model still learns.

Run: uv run --frozen python -m analysis.learning_curve (about a minute).

Measured on the pinned NHANES revision (2026-12-14), round 0 (the starting
model) to round 3: without noise 0.458, 0.819, 0.818, 0.816; with the noise
0.458, 0.804, 0.816, 0.818; the seeds' ranges overlap from round 2."""

import numpy as np
import torch

from analysis.simulation import rounds, training
from ml.dataset import cohorts, public_evaluation_rows
from ml.validation import evaluate_on

SEEDS = range(5)


def curve(noisy: bool, seed: int) -> list[float]:
    """The public AUROC of the starting model and of each round's average."""
    everyone = cohorts()
    trainers = [everyone[at] for at in training(everyone)]
    public = public_evaluation_rows()
    randomness = torch.Generator().manual_seed(1000 + seed) if noisy else None
    run = list(rounds(trainers, seed, randomness))
    models = [run[0].sent, *(each.average for each in run)]
    return [evaluate_on(model, public).auroc for model in models]


def main() -> None:
    print("noise   | public AUROC per round, mean (min to max)")
    for noisy in (False, True):
        aurocs = np.array([curve(noisy, seed) for seed in SEEDS])
        cells = [
            f"{mean:.3f} ({low:.3f} to {high:.3f})"
            for mean, low, high in zip(
                aurocs.mean(0), aurocs.min(0), aurocs.max(0), strict=True
            )
        ]
        print(f"{'derived' if noisy else 'none':<7} | {' | '.join(cells)}")


if __name__ == "__main__":
    main()
