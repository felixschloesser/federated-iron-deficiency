"""The simulation's cohort holds whom the hospital's training cohort holds
(ml/shared/dataset.py)."""

import pandas as pd

from ml.shared.cohort import FEATURES, iron_deficient
from ml.shared.dataset import NEW_CYCLE_YEAR, build_cohort, in_cohort, public_rows


def test_a_woman_pregnant_at_the_exam_is_not_in_the_cohort() -> None:
    """As a CBC ordered at the start of pregnancy is not in a hospital's
    (features/hospital/training_cohort.feature)."""
    participants = pd.DataFrame(
        {
            "RIAGENDR": ["Female"] * 3,
            "RIDAGEYR": [30.0] * 3,
            "RIDEXPRG": [
                "Yes, positive lab pregnancy test or self-reported pregnant at exam",
                "The participant was not pregnant at exam",
                None,
            ],
            "LBXFER": [20.0] * 3,
            "CRP": [1.0] * 3,
        }
        | {var: [1.0] * 3 for var in FEATURES if var != "RIDAGEYR"}
    )
    assert in_cohort(participants).tolist() == [False, True, True]


def test_a_woman_without_a_crp_is_not_in_the_cohort() -> None:
    """As a past patient without a CRP result is not in a hospital's."""
    participants = pd.DataFrame(
        {
            "RIAGENDR": ["Female"] * 2,
            "RIDAGEYR": [30.0] * 2,
            "RIDEXPRG": [None] * 2,
            "LBXFER": [20.0] * 2,
            "CRP": [1.0, None],
        }
        | {var: [1.0] * 2 for var in FEATURES if var != "RIDAGEYR"}
    )
    assert in_cohort(participants).tolist() == [True, False]


def test_with_inflammation_ferritin_below_70_is_iron_deficient() -> None:
    """WHO's cutoffs for adults: 15 ng/mL, 70 with CRP above 5 mg/L."""
    ferritin = pd.Series([14.0, 15.0, 40.0, 40.0, 69.0, 70.0])
    crp = pd.Series([1.0, 1.0, 5.0, 5.1, 12.0, 12.0])
    assert iron_deficient(ferritin, crp).tolist() == [
        True,
        False,
        False,
        True,
        True,
        False,
    ]


def test_uz_leuven_holds_three_cycles_whole_the_others_a_sample_of_one() -> None:
    """Closer to the hospitals' relative sizes by beds: 2005–2010 whole, 60% of
    2015–2016 and 50% of 2017–2018."""
    years = [2005, 2007, 2009, 2015, 2017]
    merged = pd.DataFrame(
        {
            "SEQN": range(100 * len(years)),
            "YEAR": [year for year in years for _ in range(100)],
            "RIAGENDR": "Female",
            "RIDAGEYR": 30.0,
            "RIDEXPRG": None,
            "LBXFER": 20.0,
            "CRP": 1.0,
        }
        | {var: 1.0 for var in FEATURES if var != "RIDAGEYR"}
    )
    sizes = build_cohort(merged)["cycle"].value_counts().to_dict()
    assert sizes == {"2005-2010": 300, "2015-2016": 60, "2017-2018": 50}


def test_the_public_data_holds_the_2021_2023_women_a_cohort_would() -> None:
    """Eligible, not pregnant, measured, and labelled as the training cohorts
    are; no cycle a hospital trains on."""
    merged = pd.DataFrame(
        {
            "SEQN": [4, 3, 2, 1],
            "YEAR": [NEW_CYCLE_YEAR, NEW_CYCLE_YEAR, NEW_CYCLE_YEAR, 2017],
            "RIAGENDR": ["Female", "Female", "Male", "Female"],
            "RIDAGEYR": [30.0, 40.0, 30.0, 30.0],
            "RIDEXPRG": None,
            "LBXFER": [10.0, 40.0, 10.0, 10.0],
            "CRP": 1.0,
        }
        | {var: 1.0 for var in FEATURES if var != "RIDAGEYR"}
    )
    rows = public_rows(merged)
    assert list(rows.columns) == [*FEATURES, "iron_deficient"]
    assert rows["RIDAGEYR"].tolist() == [40.0, 30.0]
    assert rows["iron_deficient"].tolist() == [0, 1]
