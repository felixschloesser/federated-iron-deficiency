"""Whether one past patient's record decides how the others are used (an open
issue of the report's R1 and R5: L4, D1 and U3)."""

import pandas as pd
import pytest

from ml.cohort import FEATURES, REFERENCE
from ml.training import dataset_size
from ml.validation import load_data


def cohort(rows: int) -> pd.DataFrame:
    """Made-up past patients, told apart by their first value: 0, 1, 2, ..."""
    return pd.DataFrame(
        {var: [float(row) for row in range(rows)] for var in FEATURES}
        | {"iron_deficient": [row % 2 for row in range(rows)]}
    )


def trained_on(rows: pd.DataFrame) -> set[int]:
    """The past patients in the training split, by their first value."""
    mean, std = REFERENCE[FEATURES[0]]
    training = load_data(rows).train
    return {
        round(float(training.dataset[at][0][0]) * std + mean)
        for at in range(dataset_size(training))
    }


@pytest.mark.privacy_issue
def test_removing_one_record_leaves_the_others_training_split_alone() -> None:
    """Threats L4 and U3 (R1, R5). The budget of the noise counts what adding or removing one record may
    change. The split into training, validation and test rows is drawn over the
    whole cohort, so removing one record moves many others between the splits,
    which the budget does not count. Pass: with one record removed, every other
    record is in the training split exactly if it was before."""
    everyone = cohort(600)
    last = len(everyone) - 1
    assert trained_on(everyone) - {last} == trained_on(everyone.iloc[:last])
