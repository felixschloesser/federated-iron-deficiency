"""Whether the startup can tell that one woman's record was in a hospital's
training cohort (the report's issue A: L4 and D1), measured on a planted record
(analysis/planted.py): every value at the highest her hospital's cohort holds,
planted at the smallest hospital that trains and found by how much her loss
drops in that hospital's updates.

Measured on the pinned NHANES revision (2026-11-24), 200 runs a side: without
protection the startup puts a run with her above a run without in 0.978 of
pairs; with each record's gradient clipped and the batches drawn at random, but
no noise, in 0.609; with the noise of ml/training.py in 0.544. With 200 runs a
side, guessing gives 0.5 with a standard error of about 0.03.

What it shows: this attack fails. Not that the noise is on, which this test
cannot tell from clipping alone (tests/quality/privacy/test_budget.py guards
that), nor that every attack fails: analysis/planted.py tries six records and
three statistics over 1,000 runs a side. A model built by the startup to single
a record out is not tried."""

import pytest

from analysis.planted import detected

SEEDS = range(200)
# The share of pairs, a run with her and a run without, that the startup may
# put in the right order: 0.5 is guessing, 1.0 is telling every time. 0.63 is
# three standard errors above what is measured with the noise.
DETECTED_AT_MOST = 0.63


@pytest.mark.nhanes
def test_the_startup_cannot_tell_a_planted_record_was_trained_on() -> None:
    """Threats L4 and D1 (issue A). Pass: over 200 seeds, the startup puts a run
    with the planted woman above a run without her in at most 63 of 100 pairs
    (AUC 0.63), from the hospital's own update. The runs are simulated without
    Flower, with the training the ClientApp runs; about a minute."""
    found = detected(SEEDS, noisy=True)
    assert found <= DETECTED_AT_MOST, found
