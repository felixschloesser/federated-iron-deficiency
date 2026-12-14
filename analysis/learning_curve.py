"""Whether the model still learns under the noise per record: the AUROC on
public data (ml.dataset.public_evaluation_rows, the 2021–2023 women the
startup evaluates each round on) of each round's model, federated over the
hospitals that train: with standard training (nothing clipped or noised), with
DP-SGD's random batches, with clipping too, and with the noise each derives
(ml/training.py), as for the
planted record (analysis/planted.py). Per round, the mean over SEEDS and the
range.

Why: the noise is large against one record's clipped gradient (its spread is
the noise multiplier times the clipping length, 2.97 at the smallest
hospital) but small against a batch's summed step, so the model still learns.

Run: uv run --frozen python -m analysis.learning_curve (about a minute).

Measured on the pinned NHANES revision (2026-12-14), mean public AUROC of
the starting model (0.458) and after rounds 1 to 3: standard training 0.822,
0.821, 0.820; random batches 0.817, 0.817, 0.816; with clipping too 0.820,
0.819, 0.817; with the noise 0.804, 0.816, 0.818. The noise costs about 0.02 after the first round and nothing by the
third; the seeds' ranges overlap from round 2."""

import numpy as np
import torch

from analysis.simulation import Protection, rounds, training
from ml.dataset import cohorts, public_evaluation_rows
from ml.validation import evaluate_on

SEEDS = range(5)


def curve(protection: Protection, seed: int) -> list[float]:
    """The public AUROC of the starting model and of each round's average."""
    everyone = cohorts()
    trainers = [everyone[at] for at in training(everyone)]
    public = public_evaluation_rows()
    randomness = torch.Generator().manual_seed(1000 + seed)
    run = list(rounds(trainers, seed, randomness, protection=protection))
    models = [run[0].sent, *(each.average for each in run)]
    return [evaluate_on(model, public).auroc for model in models]


def main() -> None:
    print("training | public AUROC per round, mean (min to max)")
    protections: tuple[Protection, ...] = ("shuffled", "sampled", "clipped", "noise")
    for protection in protections:
        aurocs = np.array([curve(protection, seed) for seed in SEEDS])
        cells = [
            f"{mean:.3f} ({low:.3f} to {high:.3f})"
            for mean, low, high in zip(
                aurocs.mean(0), aurocs.min(0), aurocs.max(0), strict=True
            )
        ]
        print(f"{protection:<8} | {' | '.join(cells)}")


if __name__ == "__main__":
    main()
