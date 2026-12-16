"""A lab record's key in the privacy budget's ledger (ml/shared/cohort.py)."""

import hashlib

import numpy as np
import pandas as pd

from ml.shared.cohort import FEATURES
from ml.shared.validation import row_keys


def frame(value: float, label: int) -> pd.DataFrame:
    return pd.DataFrame(
        {var: [value] for var in FEATURES} | {"iron_deficient": [label]}
    )


def test_a_key_is_the_sha256_of_the_records_float64_values_and_label() -> None:
    """The ClientApp and the hospital's web app each hash the values they hold,
    so the key must be a function of the values alone."""
    row = frame(3.0, 1)
    expected = hashlib.sha256(np.array([3.0] * len(FEATURES) + [1.0]).tobytes())
    assert row_keys(row) == [expected.hexdigest()]


def test_the_key_ignores_the_index_and_the_column_order() -> None:
    row = frame(3.0, 1)
    shuffled = row[["iron_deficient", *reversed(FEATURES)]].set_axis([9])
    assert row_keys(shuffled) == row_keys(row)


def test_records_with_other_values_or_labels_have_other_keys() -> None:
    assert (
        len({*row_keys(pd.concat([frame(3.0, 1), frame(3.0, 0), frame(4.0, 1)]))}) == 3
    )


def test_records_with_the_same_values_share_a_key() -> None:
    """Identical rows share a budget: conservative, as one cannot tell them apart."""
    keys = row_keys(pd.concat([frame(3.0, 1), frame(3.0, 1)]))
    assert keys[0] == keys[1]
