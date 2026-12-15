"""Inference: a screening model's probability for one CBC (ml/hospital/inference.py)."""

import pytest

from ml.hospital.inference import probability
from ml.shared.cohort import CBC_VARS
from ml.shared.final_model import Net


def test_a_complete_cbc_gets_a_probability() -> None:
    cbc = dict.fromkeys(CBC_VARS, 1.0)
    assert 0.0 <= probability(Net().state_dict(), cbc, age=30) <= 1.0


def test_a_cbc_missing_a_value_is_refused() -> None:
    cbc = dict.fromkeys(CBC_VARS[1:], 1.0)
    with pytest.raises(ValueError, match="without all its values"):
        probability(Net().state_dict(), cbc, age=30)
