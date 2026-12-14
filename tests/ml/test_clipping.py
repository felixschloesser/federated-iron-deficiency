"""The noise analysis/clipping.py compares clipping lengths at."""

import pytest

from analysis.clipping import TARGET, noise_for
from analysis.noise import budget


@pytest.mark.parametrize("size", [620, 855, 1289])
def test_the_derived_noise_spends_the_target_epsilon(size: int) -> None:
    """One default run at the derived noise spends half of ln 10, to three
    decimals."""
    assert budget(noise_for(size), size) == pytest.approx(TARGET, abs=1e-3)
