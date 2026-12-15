"""Inference: a screening model's probability for one CBC (ml/hospital/inference.py)."""

import pytest
import torch

from ml.hospital.inference import probability
from ml.shared.cohort import CBC_VARS
from ml.shared.final_model import Net


def zero_weights() -> dict[str, torch.Tensor]:
    """A net whose every weight is zero: it knows nothing, so it answers 0.5."""
    return {name: torch.zeros_like(value) for name, value in Net().state_dict().items()}


def test_a_complete_cbc_gets_the_probability_the_weights_give() -> None:
    """The output bias moves the probability and nothing else does here: a
    sigmoid of zero, then of ten, so the answer comes from the weights."""
    cbc = dict.fromkeys(CBC_VARS, 1.0)
    state = zero_weights()
    assert probability(state, cbc, age=30) == pytest.approx(0.5)
    state["net.6.bias"][0] = 10.0
    assert probability(state, cbc, age=30) == pytest.approx(0.9999546, abs=1e-6)


def test_a_cbc_missing_a_value_is_refused() -> None:
    cbc = dict.fromkeys(CBC_VARS[1:], 1.0)
    with pytest.raises(ValueError, match="without all its values"):
        probability(Net().state_dict(), cbc, age=30)
