"""The limit on the noise per record, measured: no hospital does worse with the
model of a federated run than with one it could train alone (analysis/alone.py).

A hospital would not accept a model worse than its own, so this bounds the
privacy budget from below: the noise each hospital derives so that a run spends
half of ln 10 (ml/training.py) must keep within it. The hospitals with enough
past patients train together, with the noise; a hospital with fewer fetches
their model; each is compared with the network trained on its own cohort alone,
without noise. Over 20 redrawn splits, as one split's draw moves a hospital's
difference by more than the limit.

It guards a change to the cohort, the label, the budget or who may train (ml/,
the hospital's lab records) that crosses the limit; not the aggregation, which
production leaves to Flower's FedAvg, nor the run configuration. It measures a
cost, not the benefit of training together, which cohorts drawn from one
population cannot show.

Measured on the pinned NHANES revision (2026-12-14), large, medium and small
hospital, all three training, at their derived noise of 1.36, 2.61 and 2.97:
-0.007, +0.005 and +0.005, each ± 0.002 to 0.003. At the fixed noise of 1.0
before (an epsilon of 2.2 to 6.2 per run): -0.005, +0.007 and +0.007."""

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
