"""Which NHANES 2021–2023 participants the demo seeds.

Every hospital's analyser stand-in holds the same pool: women aged 18–49 with a
complete CBC and a measured ferritin, the people the screening is for. A
practice's stock of sample IDs is a seeded random draw of the pool's numbers, so
each sample carries the blood of the participant whose number is its sample ID.
A practice's patients are drawn separately, from every group, so the demo can
show every screening outcome. Some patients also hold a past sample at their
paired hospital, so the demo can show an opt-out of training reaching a
training cohort (features/practice/opt_out.feature)."""

import enum
from typing import assert_never

import pandas as pd

from ml.shared.cohort import CBC_VARS, ELIGIBLE_GENDER, eligible, iron_deficient

# Patients per practice unless nhanes-download's --pair gives another number;
# the groups share them.
PATIENTS = 12
# Sample IDs in a practice's stock for each of its patients.
SAMPLE_IDS_PER_PATIENT = 3
# Patients holding a past sample at the paired hospital.
PAST_SAMPLES = 5


class Group(enum.Enum):
    """The kinds of patient the demo seeds, so it can show every screening
    outcome."""

    IRON_DEFICIENT = "eligible women iron deficient"
    NOT_IRON_DEFICIENT = "eligible women not iron deficient"
    MEN = "men"
    OUTSIDE_AGES = "women outside the eligible ages"

    def selects(self, rows: pd.DataFrame) -> "pd.Series[bool]":
        women = rows["gender"] == ELIGIBLE_GENDER
        screened = eligible(rows["gender"], rows["age"])
        # The training label needs both ferritin and CRP; without both, whether
        # she is iron deficient is unknown.
        known = rows["LBXFER"].notna() & rows["CRP"].notna()
        deficient = iron_deficient(rows["LBXFER"], rows["CRP"])
        match self:
            case Group.IRON_DEFICIENT:
                return screened & known & deficient
            case Group.NOT_IRON_DEFICIENT:
                return screened & known & ~deficient
            case Group.MEN:
                return ~women
            case Group.OUTSIDE_AGES:
                return women & ~screened
            case _:
                assert_never(self)


def choose(rows: pd.DataFrame, seed: int, patients: int = PATIENTS) -> pd.DataFrame:
    """Draw `patients` participants spread evenly over the groups; when they do
    not divide evenly, the first groups get one more. The same seed gives the
    same draw."""
    groups = list(Group)
    return pd.concat(
        [
            rows[group.selects(rows)].sample(
                n=patients // len(groups) + (number < patients % len(groups)),
                random_state=seed,
            )
            for number, group in enumerate(groups)
        ]
    )


def pool(rows: pd.DataFrame) -> pd.DataFrame:
    """The participants every hospital's analyser stand-in holds."""
    return rows[eligible(rows["gender"], rows["age"]) & rows["LBXFER"].notna()]


def stock(rows: pd.DataFrame, seed: int, patients: int = PATIENTS) -> pd.DataFrame:
    """A practice's stock of sample IDs: SAMPLE_IDS_PER_PATIENT numbers from the
    pool per patient, in the order drawn. The same seed gives the same stock."""
    drawn = pool(rows).sample(n=patients * SAMPLE_IDS_PER_PATIENT, random_state=seed)
    return drawn[["sample_id"]]


def patients(rows: pd.DataFrame, seed: int, count: int = PATIENTS) -> pd.DataFrame:
    """A practice's patients: their NHANES number (used to make up a name), gender
    and age."""
    chosen = choose(rows, seed, count)
    return chosen.rename(columns={"sample_id": "seqn"})[["seqn", "gender", "age"]]


def in_cohort(records: pd.DataFrame) -> "pd.Series[bool]":
    """True for each lab record a training cohort holds, by the hospital's rule
    (web/hospital/cohort/models.py's eligible): a woman aged 18-49 with a
    complete CBC, a ferritin and a CRP result, not at the start of pregnancy."""
    return (
        eligible(records["gender"], records["age"])
        & records[CBC_VARS].notna().all(axis=1)
        & records["LBXFER"].notna()
        & records["CRP"].notna()
        & (records["pregnant"].astype(str) != "True")
    )


def past_samples(
    records: pd.DataFrame, chosen: pd.DataFrame, partition: int, parties: int
) -> pd.DataFrame:
    """Some of a practice's patients with a sample they sent their paired
    hospital in the past: their NHANES number and the sample's ID. The hospital
    attributes its past samples to its practices in turn
    (demo/seeding/parties.py's seed_lab_records), so the practice's share of
    `records` is every `parties`-th, and its first patients hold the first of
    them that a training cohort holds, so that opting one out reaches it."""
    held = in_cohort(records).tolist()
    share = [
        f"past-{number + 1}"
        for number in range(len(records))
        if number % parties == partition and held[number]
    ]
    count = min(PAST_SAMPLES, len(share), len(chosen))
    return pd.DataFrame(
        {"seqn": chosen["seqn"].head(count).tolist(), "sample_id": share[:count]}
    )
