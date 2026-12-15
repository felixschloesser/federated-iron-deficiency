"""What keeps a hospital's training private, each guarded by what would undo it
(ml/hospital/training.py, ml/shared/validation.py)."""

import os
from collections.abc import Iterator
from typing import Any

import pandas as pd
import pytest
import torch
from opacus import PrivacyEngine

from ml.hospital import training
from ml.hospital.training import (
    MAX_GRADIENT_NORM,
    dataset_size,
    hospital_randomness,
    train,
)
from ml.shared.cohort import FEATURES
from ml.shared.final_model import Net
from ml.shared.validation import load_data

# A noise multiplier to train with; a hospital derives its own (run_noise).
NOISE = 1.0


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
    train(
        net,
        load_data(cohort(200), 32).train,
        torch.Generator().manual_seed(seed),
        NOISE,
    )
    return torch.cat([weights.flatten() for weights in net.state_dict().values()])


def test_training_draws_its_batches_and_noise_from_the_randomness_it_is_given() -> None:
    """The hospital's own randomness decides the weights it sends, not the
    run's seed, which the startup chooses."""
    assert torch.equal(weights_after_training(1), weights_after_training(1))
    assert not torch.equal(weights_after_training(1), weights_after_training(2))


def test_a_split_smaller_than_one_batch_is_refused() -> None:
    trainloader = load_data(cohort(100), 128).train
    with pytest.raises(ValueError, match="fewer than one batch of 128"):
        train(Net(), trainloader, torch.Generator(), NOISE)


def test_training_adds_noise() -> None:
    """A network whose weights are all zero learns nothing in its first layer:
    no record's gradient reaches it. Pass: the first layer has moved all the
    same after training, which only the noise can have done."""
    net = Net()
    for weights in net.parameters():
        torch.nn.init.zeros_(weights)
    train(
        net, load_data(cohort(200), 32).train, torch.Generator().manual_seed(1), NOISE
    )
    first_layer = next(net.parameters())
    assert first_layer.abs().sum() > 0


def test_training_hands_opacus_the_noise_the_clipping_and_the_hospitals_randomness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pass: Opacus is given the noise it was handed and the clipping norm of
    ml/hospital/training.py, is left to draw the batches at random, and draws both them
    and the noise from the generator the hospital passed in. This checks what
    is asked of Opacus, not what Opacus then does."""
    handed: dict[str, Any] = {}
    make_private = PrivacyEngine.make_private

    def watched(engine: Any, **asked: Any) -> Any:
        handed.update(asked)
        return make_private(engine, **asked)

    monkeypatch.setattr(PrivacyEngine, "make_private", watched)
    randomness = torch.Generator().manual_seed(1)
    train(Net(), load_data(cohort(200), 32).train, randomness, NOISE)
    assert handed["noise_multiplier"] == NOISE
    assert handed["max_grad_norm"] == MAX_GRADIENT_NORM
    assert handed.get("poisson_sampling", True) is True
    assert handed["noise_generator"] is randomness
    assert handed["data_loader"].generator is randomness


def test_no_record_changes_how_another_is_read() -> None:
    """The standardization is fixed, not computed from the cohort. Pass: with
    one past patient's values changed, every other past patient's standardized
    values are what they were."""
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
    """PyTorch keeps 32 bits of a seed, few enough to try them all. Pass: the
    generator's state is filled from the operating system, every one of its 624
    words, so that changing the last word alone changes what it draws."""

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
    first, second = hospital_randomness(), hospital_randomness()
    assert not torch.equal(
        torch.randn(8, generator=first), torch.randn(8, generator=second)
    )
