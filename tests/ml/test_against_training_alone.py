"""The limit on the noise per record, measured: no hospital does worse with the
model of a federated run than with one it could train alone (analysis/alone.py).

A hospital would not accept a model worse than its own, so this bounds the
noise from above: ml/training.py trains with the most that keeps within it. The
hospitals with enough past patients train together, with the noise; a hospital
with fewer fetches their model; each is compared with the network trained on
its own cohort alone, without noise. Over 20 redrawn splits, as one split's
draw moves a hospital's difference by more than the limit.

It guards a change to the cohort, the label, the noise or who may train (ml/,
the hospital's lab records) that crosses the limit; not the aggregation, which
production leaves to Flower's FedAvg, nor the run configuration. It measures a
cost, not the benefit of training together, which cohorts drawn from one
population cannot show.

Measured on the pinned NHANES revision (2026-12-13), large, medium and small
hospital, all three training: −0.005, +0.007 and +0.007, each ± 0.001 to
0.003. At a noise of 2.0: −0.010, +0.004 and +0.003; the large hospital's
−0.0102 just misses the limit."""

import pytest

from analysis.alone import differences
from analysis.simulation import training
from ml.dataset import cohorts as cycle_cohorts

pytestmark = pytest.mark.nhanes

# How much worse than its own model a hospital's may be on average: less than a
# laboratory would notice, and about what 20 splits resolve.
NO_WORSE_BY = 0.01


def test_no_hospital_does_worse_than_training_alone() -> None:
    cohorts = cycle_cohorts()
    worse = differences(cohorts, training(cohorts), noisy=True).mean(axis=0)
    assert worse.min() >= -NO_WORSE_BY, worse
