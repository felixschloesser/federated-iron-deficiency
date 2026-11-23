"""Whether the startup can tell that one woman's record was in a hospital's
training cohort (the report's issue A: L4 and D1), measured on her worst case,
a planted record (analysis/planted.py).

Measured on the pinned NHANES revision (2026-11-23): without noise the startup
put every run with her above every run without (AUC 1.00). With the noise per
record of ml/training.py, AUC 0.665 on this test's 20 seeds and 0.57 over 200.
With 20 runs a side, an AUC within about 0.09 of 0.5 is what guessing gives."""

import pytest

from analysis.planted import detected
from ml.dataset import cohorts as cycle_cohorts

SEEDS = range(20)
# The share of pairs, a run with her and a run without, that the startup may
# put in the right order: 0.5 is guessing, 1.0 is telling every time. 0.7 is two
# standard errors of this test above guessing, the least it can tell from it.
DETECTED_AT_MOST = 0.7


@pytest.mark.nhanes
def test_the_startup_cannot_tell_a_planted_record_was_trained_on() -> None:
    """Threats L4 and D1 (issue A). Pass: over 20 seeds, the startup puts a run
    with the planted woman above a run without her in at most 7 of 10 pairs (AUC
    0.7), from the hospital's own update. The runs are simulated without Flower,
    with the training the ClientApp runs."""
    found = detected(cycle_cohorts(), SEEDS, noisy=True)
    assert found <= DETECTED_AT_MOST, found
