"""A training split too small to draw batches from is refused (ml/training.py)."""

import pandas as pd
import pytest
import torch

from ml.cohort import FEATURES
from ml.final_model import Net
from ml.training import train
from ml.validation import load_data


def cohort(rows: int) -> pd.DataFrame:
    return pd.DataFrame(
        {var: [float(row) for row in range(rows)] for var in FEATURES}
        | {"iron_deficient": [row % 2 for row in range(rows)]}
    )


def weights_after_training(seed: int) -> torch.Tensor:
    """A network's weights after one epoch on the same cohort, from the same
    initial weights, with the batches and the noise drawn from `seed`."""
    torch.manual_seed(0)
    net = Net()
    train(net, load_data(cohort(200), 32).train, torch.Generator().manual_seed(seed))
    return torch.cat([weights.flatten() for weights in net.state_dict().values()])


def test_training_draws_its_batches_and_noise_from_the_randomness_it_is_given() -> None:
    """The hospital's own randomness decides the weights it sends, not the
    run's seed, which the startup chooses."""
    assert torch.equal(weights_after_training(1), weights_after_training(1))
    assert not torch.equal(weights_after_training(1), weights_after_training(2))


def test_a_split_smaller_than_one_batch_is_refused() -> None:
    trainloader = load_data(cohort(100), 128).train
    with pytest.raises(ValueError, match="fewer than one batch of 128"):
        train(Net(), trainloader, torch.Generator())
