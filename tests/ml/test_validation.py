"""How ml/shared/validation.py splits a cohort into training, validation and test rows."""

import pandas as pd
import pytest
import torch

from analysis.planted import trained_on
from ml.shared.cohort import FEATURES
from ml.shared.final_model import Net
from ml.shared.validation import auroc, split_frames


def cohort(rows: int, deficient_every: int = 2) -> pd.DataFrame:
    """Made-up past patients, each different."""
    return pd.DataFrame(
        {var: [float(row) for row in range(rows)] for var in FEATURES}
        | {"iron_deficient": [int(row % deficient_every == 0) for row in range(rows)]}
    )


def test_each_split_holds_about_its_share() -> None:
    """Records are assigned one by one, so the shares are 64/16/20 only on
    average: within two percentage points on 5,000 records."""
    splits = split_frames(cohort(5000), seed=42)
    shares = [len(frame) / 5000 for frame in splits]
    assert shares == pytest.approx([0.64, 0.16, 0.20], abs=0.02)


def test_another_seed_draws_another_split() -> None:
    """The analyses redraw the split with each seed."""
    first = set(split_frames(cohort(600), seed=1).train[FEATURES[0]])
    second = set(split_frames(cohort(600), seed=2).train[FEATURES[0]])
    assert first != second


def test_the_same_seed_draws_the_same_split() -> None:
    """Training and the hospital's validation split a cohort the same way."""
    first = split_frames(cohort(600), seed=42).test
    second = split_frames(cohort(600), seed=42).test
    assert first.equals(second)


def test_a_test_split_of_one_class_is_refused_with_its_reason() -> None:
    """A cohort whose test split holds no iron-deficient woman cannot be
    validated: the refusal says so, rather than failing inside the AUROC."""
    no_one_deficient = cohort(200, deficient_every=10**9)
    no_one_deficient["iron_deficient"] = 0
    with pytest.raises(ValueError, match="one class"):
        auroc(
            {key: torch.zeros_like(value) for key, value in Net().state_dict().items()},
            no_one_deficient,
        )


def test_trained_on_agrees_with_the_split() -> None:
    """The audit plants its canary by this rule, so it must be the split's."""
    rows = cohort(300)
    training = set(split_frames(rows, seed=42).train[FEATURES[0]])
    for _, row in rows.iterrows():
        assert trained_on(row, int(row["iron_deficient"]), 42) == (
            row[FEATURES[0]] in training
        )
