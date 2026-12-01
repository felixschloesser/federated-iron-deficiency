"""Whether the startup can tell that one woman's record was in a hospital's
training cohort (the report's issue A: L4 and D1), measured on a planted record
(analysis/planted.py): every value at the highest her hospital's cohort holds,
planted at the smallest hospital that trains and found by how much her loss
drops in that hospital's updates. Every run starts from the same model, as the
startup sends it.

Measured on the pinned NHANES revision (2026-12-01), 200 runs a side: without
protection the startup tells every run with her from every run without (AUC
1.000); with each record's gradient clipped and the batches drawn at random,
but no noise, 0.615; with the noise of ml/training.py, 0.604. With 200 runs a
side, guessing gives 0.5 with a standard error of about 0.03.

What it shows: this attack finds her little better than a guess, where it found
her every time. It is a guard against that getting worse, not a proof of
safety. It cannot tell the noise from clipping alone
(tests/quality/privacy/test_budget.py guards the noise), and other attacks may
do better: analysis/planted.py tries eight records and four statistics over
1,000 runs a side. A model built by the startup to single a record out is not
tried."""

import pytest

from analysis.planted import detected

SEEDS = range(200)
# The share of pairs, a run with her and a run without, that the startup may
# put in the right order: 0.5 is guessing, 1.0 is telling every time. 0.66 is
# two standard errors above what is measured with the noise.
DETECTED_AT_MOST = 0.66


@pytest.mark.nhanes
def test_the_startup_cannot_tell_a_planted_record_was_trained_on() -> None:
    """Threats L4 and D1 (issue A). Pass: over 200 seeds, the startup puts a run
    with the planted woman above a run without her in at most 66 of 100 pairs
    (AUC 0.66), from the hospital's own update. The runs are simulated without
    Flower, with the training the ClientApp runs; about a minute."""
    found = detected(SEEDS, noisy=True)
    assert found <= DETECTED_AT_MOST, found
