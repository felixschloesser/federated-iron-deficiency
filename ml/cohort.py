"""Who belongs in the training cohort, and which values the model reads.

Both the training code and the hospital's web app import this, so a change here
changes both. It imports nothing outside the standard library at run time, so a
web app can use it without the training libraries installed."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pandas as pd

CBC_VARS = [
    "LBXWBCSI",
    "LBXRBCSI",
    "LBXHGB",
    "LBXHCT",
    "LBXMCVSI",
    "LBXMC",
    "LBXMCHSI",
    "LBXRDW",
    "LBXPLTSI",
    "LBXMPSI",
    "LBDLYMNO",
    "LBDNENO",
    "LBDMONO",
]
FEATURES = CBC_VARS + ["RIDAGEYR"]
# The mean and standard deviation every hospital standardizes each value with,
# in FEATURES order: those of the eligible women of NHANES 2021–2023, a cycle no
# hospital trains on (tests/ml/test_reference.py). Fixed here and not computed
# from a hospital's own past patients, because a record that moves its
# hospital's mean and std changes how the model reads every other record there,
# and the noise added in training (ml/training.py) covers none of that: a record
# with a value ten times too large was found in every run. The price is that a
# hospital whose analyser reads off the others' no longer has that cancelled.
REFERENCE = {
    "LBXWBCSI": (7.275, 2.138),
    "LBXRBCSI": (4.491, 0.3771),
    "LBXHGB": (13.02, 1.28),
    "LBXHCT": (38.8, 3.36),
    "LBXMCVSI": (86.61, 6.276),
    "LBXMC": (33.53, 0.9427),
    "LBXMCHSI": (29.07, 2.587),
    "LBXRDW": (13.89, 1.643),
    "LBXPLTSI": (285.2, 70.15),
    "LBXMPSI": (8.173, 0.9098),
    "LBDLYMNO": (2.181, 0.6376),
    "LBDNENO": (4.366, 1.735),
    "LBDMONO": (0.5164, 0.1627),
    "RIDAGEYR": (33.9, 8.994),
}
# WHO's definition of iron deficiency in adults (WHO ferritin guideline 2020,
# recommendations 1.1 and 1.2): ferritin below 15 ng/mL, or below 70 ng/mL when
# there is inflammation, meaning CRP above 5 mg/L.
FERRITIN_CUTOFF = 15.0
INFLAMED_FERRITIN_CUTOFF = 70.0
INFLAMMATION_CRP = 5.0
# Who is screened: women of reproductive age.
ELIGIBLE_SEX = "Female"
ELIGIBLE_AGES = (18, 49)
# The fewest past patients a training cohort may hold. Training adds noise per
# record (ml/training.py), and the smaller the cohort, the more of the privacy
# budget each run spends on it. From 500 on, one run at the default
# configuration spends an epsilon below ln 1000, about 6.9: beyond that, the
# guarantee no longer limits an attacker who wrongly suspects 1 woman in 1,000.
# Follows from the noise and the run configuration; analysis/noise.py prints it,
# and tests/quality/privacy/test_budget.py fails if they drift apart. A hospital
# with fewer does not train; it fetches the screening model like any other.
MIN_PAST_PATIENTS = 500


def eligible(sex: "pd.Series", age: "pd.Series") -> "pd.Series[bool]":
    """True for women aged 18–49: the people who are screened and whom the model
    trains on. `sex` uses NHANES's labels."""
    return (sex == ELIGIBLE_SEX) & age.between(*ELIGIBLE_AGES)


def iron_deficient(ferritin: "pd.Series", crp: "pd.Series") -> "pd.Series[bool]":
    """The training label: ferritin below 15 ng/mL, or below 70 ng/mL with
    inflammation."""
    return (ferritin < FERRITIN_CUTOFF) | (
        (crp > INFLAMMATION_CRP) & (ferritin < INFLAMED_FERRITIN_CUTOFF)
    )
