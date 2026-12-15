"""What keeps a hospital's noise and standardization from betraying a record
(the report's R1: L4, D1, DD2; ml/hospital/training.py, ml/shared/validation.py)."""

import os
from collections.abc import Iterator

import pandas as pd
import pytest
import torch

from ml.hospital import training
from ml.hospital.training import dataset_size, hospital_randomness
from ml.shared.cohort import FEATURES
from ml.shared.validation import load_data


def cohort(rows: int) -> pd.DataFrame:
    return pd.DataFrame(
        {var: [float(row) for row in range(rows)] for var in FEATURES}
        | {"iron_deficient": [row % 2 for row in range(rows)]}
    )


def test_no_record_changes_how_another_is_read() -> None:
    """Threats L4 and D1 (R1). Pass: the standardization is fixed, not computed
    from the cohort, so with one past patient's values changed, every other past
    patient's standardized values are what they were."""
    before = cohort(200)
    after = before.copy()
    after.loc[0, FEATURES] = 1e6
    # Compared as sets of rows: a record's split follows its values, so the
    # changed record may move to another split, and the others' order with it.
    read = [
        {
            tuple(split.dataset[at][0].tolist())
            for split in load_data(rows, 32)
            for at in range(dataset_size(split))
        }
        for rows in (before, after)
    ]
    assert len(read[0] - read[1]) == 1
    assert len(read[1] - read[0]) == 1


def test_a_hospitals_randomness_comes_whole_from_the_operating_system(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Threats L4 and D1 (R1): PyTorch keeps 32 bits of a seed, few enough to try them
    all. Pass: the generator's state is filled from the operating system, every
    one of its 624 words, so that changing the last word alone changes what it
    draws."""

    def filled_with(words: list[int]) -> torch.Tensor:
        served: Iterator[int] = iter(words)
        monkeypatch.setattr(
            os, "urandom", lambda count: next(served).to_bytes(count, "little")
        )
        # More draws than the state has words, so that each word has its say.
        return torch.randn(2 * training.WORDS, generator=hospital_randomness())

    same = [7] * training.WORDS
    other_last = [7] * (training.WORDS - 1) + [8]
    assert torch.equal(filled_with(same), filled_with(same))
    assert not torch.equal(filled_with(same), filled_with(other_last))


def test_two_hospitals_do_not_draw_the_same_noise() -> None:
    """Threats L4 and D1 (R1). Pass: two generators a hospital makes one after the
    other draw different noise."""
    first, second = hospital_randomness(), hospital_randomness()
    assert not torch.equal(
        torch.randn(8, generator=first), torch.randn(8, generator=second)
    )
