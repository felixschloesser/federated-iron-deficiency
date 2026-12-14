"""The best classifier central training reaches, against the federated model:
what federating costs in accuracy, and whether another kind of model would do
better.

Central training pools the three hospitals' training splits, which no hospital
would allow; it is the yardstick. Compared: the product's network trained on
the pool for several numbers of epochs, a logistic regression, gradient
boosting and a random forest, all without noise; and the federated model
without the noise per record and with it. AUROC on the pooled validation split,
on the pooled test split and on each hospital's test split; seeded models are
the mean over 5 seeds. No model is tuned.

Measured on the pinned NHANES revision (2026-12-14), AUROC on the pooled test
split: federated without noise 0.818, with the noise each hospital derives
0.810; the central network 0.815, 0.824, 0.821 and 0.817 at 3, 10, 30 and 100
epochs; logistic regression 0.821; random forest 0.807; gradient boosting
0.799. The task saturates near 0.82, so the noise has little to take away."""

from collections.abc import Callable

import numpy as np
import numpy.typing as npt
import pandas as pd
import torch
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from torch import nn
from torch.utils.data import DataLoader

from analysis.simulation import CONFIG, federated
from ml.cohort import FEATURES
from ml.dataset import cohorts
from ml.final_model import Net
from ml.validation import SEED, TabularDataset, _split_frames, evaluate, load_data

SEEDS = range(5)

Numbers = npt.NDArray[np.float64]
# A fitted model: the probability of iron deficiency for each row of a frame.
Predict = Callable[[pd.DataFrame], Numbers]


def labels(rows: pd.DataFrame) -> Numbers:
    return rows["iron_deficient"].to_numpy(dtype=np.float64)


def main() -> None:
    all_cohorts = cohorts()
    frames = [_split_frames(cohort, SEED) for cohort in all_cohorts]
    pool = pd.concat([frame.train for frame in frames])
    validation = pd.concat([frame.validation for frame in frames])
    tests = [frame.test for frame in frames]
    mean, std = pool[FEATURES].mean(), pool[FEATURES].std()

    def standardized(rows: pd.DataFrame) -> npt.NDArray[np.float32]:
        return ((rows[FEATURES] - mean) / std).to_numpy(dtype=np.float32, copy=True)

    def aurocs(predict: Predict) -> list[float]:
        return [
            roc_auc_score(labels(validation), predict(validation)),
            roc_auc_score(
                np.concatenate([labels(test) for test in tests]),
                np.concatenate([predict(test) for test in tests]),
            ),
            *(roc_auc_score(labels(test), predict(test)) for test in tests),
        ]

    def network(epochs: int) -> Callable[[int], Predict]:
        def fit(seed: int) -> Predict:
            torch.manual_seed(seed)
            net = Net()
            batches = DataLoader(
                TabularDataset(
                    standardized(pool), labels(pool).astype(np.float32, copy=True)
                ),
                batch_size=CONFIG["batch-size"],
                shuffle=True,
                generator=torch.Generator().manual_seed(seed),
                drop_last=True,
            )
            criterion = nn.BCEWithLogitsLoss()
            optimiser = torch.optim.Adam(
                net.parameters(),
                lr=CONFIG["learning-rate"],
                weight_decay=CONFIG["weight-decay"],
            )
            net.train()
            for _ in range(epochs):
                for features, target in batches:
                    optimiser.zero_grad()
                    criterion(net(features), target).backward()
                    optimiser.step()
            net.eval()

            def predict(rows: pd.DataFrame) -> Numbers:
                with torch.no_grad():
                    logits = net(torch.from_numpy(standardized(rows)))
                return torch.sigmoid(logits).numpy().astype(np.float64)

            return predict

        return fit

    def boosting(seed: int) -> Predict:
        model = HistGradientBoostingClassifier(early_stopping=True, random_state=seed)
        model.fit(pool[FEATURES], labels(pool))
        return lambda rows: model.predict_proba(rows[FEATURES])[:, 1]

    def forest(seed: int) -> Predict:
        model = RandomForestClassifier(500, min_samples_leaf=5, random_state=seed)
        model.fit(pool[FEATURES], labels(pool))
        return lambda rows: model.predict_proba(rows[FEATURES])[:, 1]

    def regression(seed: int) -> Predict:
        model = LogisticRegression(max_iter=5000).fit(standardized(pool), labels(pool))
        return lambda rows: model.predict_proba(standardized(rows))[:, 1]

    def federated_aurocs(seed: int, *, noisy: bool) -> list[float]:
        """The federated model, evaluated through the hospitals' own loaders."""
        randomness = torch.Generator().manual_seed(seed) if noisy else None
        model = federated(all_cohorts, seed, randomness)
        splits = [load_data(cohort) for cohort in all_cohorts]
        on_validation = [evaluate(model, split.validation) for split in splits]
        on_test = [evaluate(model, split.test) for split in splits]
        return [
            *(
                roc_auc_score(
                    np.concatenate([result.labels for result in results]),
                    np.concatenate([result.probabilities for result in results]),
                )
                for results in (on_validation, on_test)
            ),
            *(result.auroc for result in on_test),
        ]

    rows: dict[str, list[list[float]]] = {
        "federated, no noise": [federated_aurocs(seed, noisy=False) for seed in SEEDS],
        "federated, noise (the product)": [
            federated_aurocs(seed, noisy=True) for seed in SEEDS
        ],
        **{
            f"central network, {epochs} epochs": [
                aurocs(network(epochs)(seed)) for seed in SEEDS
            ]
            for epochs in (3, 10, 30, 100)
        },
        "central logistic regression": [aurocs(regression(0))],
        "central gradient boosting": [aurocs(boosting(seed)) for seed in SEEDS],
        "central random forest": [aurocs(forest(seed)) for seed in SEEDS],
    }
    print(
        f"training rows {len(pool)}, validation {len(validation)},"
        f" test {sum(len(test) for test in tests)}"
    )
    print(f"{'':<31} | valid | test  | test per hospital (L, M, S)")
    for name, values in rows.items():
        valid, test, *per_hospital = np.array(values).mean(axis=0)
        print(
            f"{name:<31} | {valid:.3f} | {test:.3f} | "
            + ", ".join(f"{value:.3f}" for value in per_hospital)
        )


if __name__ == "__main__":
    main()
