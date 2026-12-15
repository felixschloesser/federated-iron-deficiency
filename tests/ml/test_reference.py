"""Where the fixed standardization comes from (ml.shared.cohort.REFERENCE)."""

import pytest

from ml.shared.cohort import FEATURES, REFERENCE, eligible
from ml.shared.dataset import new_cycle_participants

pytestmark = pytest.mark.nhanes


def test_the_reference_values_are_those_of_the_cycle_no_hospital_trains_on() -> None:
    """The mean and std every hospital standardizes with are those of the
    eligible women of NHANES 2021–2023, to four significant figures: public
    data, and no hospital's past patients."""
    women = new_cycle_participants().rename(columns={"age": "RIDAGEYR"})
    women = women[eligible(women["gender"], women["RIDAGEYR"])]
    assert list(REFERENCE) == FEATURES
    for var, (mean, std) in REFERENCE.items():
        assert mean == pytest.approx(women[var].mean(), rel=5e-4), var
        assert std == pytest.approx(women[var].std(), rel=5e-4), var
