"""Whether the startup can tell that one woman's record was in a hospital's
training cohort (the report's R1: L4 and D1), measured on a planted record
(analysis/planted.py): every value at the highest her hospital's cohort holds,
planted at the smallest hospital that trains and found by how much her loss
drops in that hospital's updates. Every run starts from the same model, as the
startup sends it.

Measured on the pinned NHANES revision, 200 runs a side: without protection
the startup tells every run with her from every run without (AUC 1.000), with
the batches shuffled at random as without; with DP-SGD's random batches but
no clipping or noise, 0.829; with each record's gradient clipped and the
batches drawn at random, but no noise, 0.618; with the noise her hospital
derives for a run of half of ln 10 (ml/hospital/training.py), 0.508 (all 2026-12-14). With 200 runs a side, guessing
gives 0.5 with a standard error of about 0.03.

What it shows: this attack finds her little better than a guess, where it found
her every time. It is a guard against that getting worse, not a proof of
safety. It cannot tell the noise from clipping alone
(tests/ml/test_training.py guards the noise), and other attacks may
do better: analysis/planted.py tries eight records and four statistics over
1,000 runs a side. A model built by the startup to single a record out is not
tried."""

import pytest

from analysis.planted import AVERAGE, detected

SEEDS = range(200)
# The share of pairs, a run with her and a run without, that the startup may
# put in the right order: 0.5 is guessing, 1.0 is telling every time. 0.55 is
# within two standard errors (about 0.03 each) of guessing; measured with the
# derived noise: 0.508 for this canary, 0.545 for the average one.
DETECTED_AT_MOST = 0.55


@pytest.mark.nhanes
def test_the_startup_cannot_tell_a_planted_record_was_trained_on() -> None:
    """Threats L4 and D1 (R1). Pass: over 200 seeds, the startup puts a run
    with the planted woman above a run without her in at most 55 of 100 pairs
    (AUC 0.55; guessing gives 0.5; without protection 1.000, with clipping
    alone about 0.62), from the hospital's own update. The runs are simulated without
    Flower, with the training the ClientApp runs; about a minute."""
    found = detected(SEEDS, protection="noise")
    assert found <= DETECTED_AT_MOST, found


@pytest.mark.nhanes
def test_the_startup_cannot_tell_an_average_record_was_trained_on() -> None:
    """Threats L4 and D1 (R1), for an ordinary woman: a planted record at
    her hospital's median values. Pass: as for the outlier, at most 55 of 100
    pairs over 200 seeds (measured 2026-12-14: 0.545; without the noise 1.000,
    since training then has no randomness and the startup knows where it began)."""
    found = detected(SEEDS, protection="noise", canary_at=AVERAGE)
    assert found <= DETECTED_AT_MOST, found


# How well the startup must find her without protection for the two tests above
# to mean anything: well above guessing, so the attack has power.
FOUND_AT_LEAST = 0.7


@pytest.mark.nhanes
def test_without_protection_the_startup_finds_a_planted_record() -> None:
    """Threats L4 and D1 (R1), the audit's power: trained with random batches, as training
    without protection is, but without clipping or noise. Pass: over 200 seeds
    the startup puts a run with the planted woman above a run without her in at
    least 70 of 100 pairs. Without this, the tests above could pass because
    the attack finds nothing at all."""
    found = detected(SEEDS, protection="shuffled")
    assert found >= FOUND_AT_LEAST, found
