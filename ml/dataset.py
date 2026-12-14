"""Build the training cohorts and the demo's data from the merged NHANES dataset
on Hugging Face."""

from pathlib import Path

import pandas as pd

from ml.cohort import CBC_VARS, FEATURES, eligible, iron_deficient

# NHANES merged into one row per participant and cycle, pinned to a fixed revision.
HF_DATASET = "gracemyu/nhanes-merged"
HF_REVISION = "2069b6643803fdf1a110b3c632dfc0fe3bb0b08d"
HF_DATA_FILE = "merged_deduped.parquet"

# The NHANES cycles each hospital trains on, named by the years they span
# (demo/compose.yaml assigns them); the values are the cycles' first survey
# years. Only these cycles before 2021 have ferritin and CRP in the pinned file.
CYCLES = {
    "2005-2010": (2005, 2007, 2009),
    "2015-2016": (2015,),
    "2017-2018": (2017,),
}
# The cycles are about the same size (1,200 to 1,650 women each), so the second
# and third hospitals keep only a fixed random sample of theirs. With the first
# hospital's three cycles whole, the cohorts come closer to the real hospitals'
# relative sizes by beds (UZ Leuven 1,800, Heilig Hart Leuven 287, AZ Diest 224)
# while the smallest still holds ml.cohort.MIN_PAST_PATIENTS.
CYCLE_FRACTIONS = {"2015-2016": 0.6, "2017-2018": 0.5}
# No hospital trains on the latest cycle, 2021–2023, so the demo uses it for the
# new routine blood counts (any sex and age) that are screened after training,
# and the startup evaluates each round's model on it (public_evaluation_rows).
NEW_CYCLE_YEAR = 2021

# Merged columns are named `{source_table}_{variable}` in lowercase.
HF_COLUMNS = {
    "seqn": "SEQN",
    "year": "YEAR",
    "demo_riagendr": "RIAGENDR",
    "demo_ridageyr": "RIDAGEYR",
    "demo_ridexprg": "RIDEXPRG",
    **{f"cbc_{var.lower()}": var for var in CBC_VARS},
    "fertin_lbxfer": "LBXFER",
    "crp_lbxcrp": "LBXCRP",
    "hscrp_lbxhscrp": "LBXHSCRP",
}


def _renamed(table: pd.DataFrame) -> pd.DataFrame:
    """Rename the merged table's columns to NHANES's own names and add CRP in mg/L.
    CRP comes from the high-sensitivity assay where a cycle has it (already in
    mg/L), otherwise from the standard assay (in mg/dL, so times 10)."""
    renamed = table.rename(columns=HF_COLUMNS)
    return renamed.assign(CRP=renamed["LBXHSCRP"].fillna(renamed["LBXCRP"] * 10))


def pregnant(participants: pd.DataFrame) -> "pd.Series[bool]":
    """True for each participant pregnant at the exam; NHANES labels a positive
    answer "Yes, …"."""
    return participants["RIDEXPRG"].fillna("").str.startswith("Yes")


def in_cohort(participants: pd.DataFrame) -> "pd.Series[bool]":
    """True for each participant who belongs in the training cohort: eligible,
    not pregnant (a CBC at the start of pregnancy is not screened), and with
    every feature, a ferritin and a CRP."""
    return (
        eligible(participants["RIAGENDR"], participants["RIDAGEYR"])
        & ~pregnant(participants)
        & participants[FEATURES + ["LBXFER", "CRP"]].notna().all(axis=1)
    )


def hospital_share(participants: pd.DataFrame, cycle: str) -> pd.DataFrame:
    """The hospital's fixed random sample of its cycles' participants, in SEQN
    order. The simulation's cohort and the hospital's seeded lab records both
    use this draw, so a training cohort the hospital provides from its lab
    records holds the same rows a simulation trains on."""
    # Sorted before sampling so the draw does not depend on the input's row
    # order. SEQN, NHANES's respondent number, increases across cycles.
    return (
        participants.sort_values("SEQN")
        .sample(frac=CYCLE_FRACTIONS.get(cycle, 1.0), random_state=0)
        .sort_values("SEQN")
    )


def build_cohort(merged: pd.DataFrame) -> pd.DataFrame:
    """Reduce the merged NHANES table to each hospital's labelled training
    cohort, in SEQN order."""
    cohort = pd.concat(
        [
            hospital_share(
                merged[merged["YEAR"].isin(years) & in_cohort(merged)], cycle
            ).assign(cycle=cycle)
            for cycle, years in sorted(CYCLES.items())
        ]
    ).sort_values("SEQN")
    return labelled(cohort)[FEATURES + ["iron_deficient", "cycle"]]


def labelled(participants: pd.DataFrame) -> pd.DataFrame:
    """The participants with the training label, renumbered from 0."""
    return participants.assign(
        iron_deficient=iron_deficient(
            participants["LBXFER"], participants["CRP"]
        ).astype(int)
    ).reset_index(drop=True)


def public_rows(merged: pd.DataFrame) -> pd.DataFrame:
    """The 2021–2023 participants who would belong in a training cohort,
    labelled as the cohorts are, in SEQN order: public data no hospital trains
    on, which the startup evaluates each round's model on."""
    new = merged[merged["YEAR"] == NEW_CYCLE_YEAR]
    rows = labelled(new[in_cohort(new)].sort_values("SEQN"))
    return rows[FEATURES + ["iron_deficient"]]


def _merged() -> pd.DataFrame:
    """Every participant of every cycle, read from the pinned file. huggingface_hub
    caches the file, so it is downloaded only once."""
    from huggingface_hub import hf_hub_download

    path = hf_hub_download(
        HF_DATASET, HF_DATA_FILE, repo_type="dataset", revision=HF_REVISION
    )
    return _renamed(pd.read_parquet(path, columns=list(HF_COLUMNS)))


def cohorts() -> list[pd.DataFrame]:
    """Each hospital's cohort, in `CYCLES` order; a simulation's partition ID indexes
    this list."""
    cohort = build_cohort(_merged())
    return [cohort[cohort["cycle"] == cycle].reset_index(drop=True) for cycle in CYCLES]


def _load_cycles(*years: int) -> pd.DataFrame:
    """Every participant of the NHANES cycles that start in `years`."""
    merged = _merged()
    return merged[merged["YEAR"].isin(years)]


def participants(cycle: str) -> pd.DataFrame:
    """The hospital's share of the participants of `cycle` (one or more NHANES
    cycles) who have every feature, which the demo seeds as the hospital's past
    lab records. Each row has ferritin and CRP (mg/L) where NHANES measured
    them, and whether the participant was pregnant; rows are in SEQN order."""
    measured = _load_cycles(*CYCLES[cycle]).dropna(subset=FEATURES)
    cohort = in_cohort(measured)
    sampled = pd.concat(
        [
            hospital_share(measured[cohort], cycle),
            hospital_share(measured[~cohort], cycle),
        ]
    ).sort_values("SEQN")
    return pd.DataFrame(
        {
            "sex": sampled["RIAGENDR"],
            "age": sampled["RIDAGEYR"].astype(int),
            **{var: sampled[var] for var in CBC_VARS},
            "LBXFER": sampled["LBXFER"],
            "CRP": sampled["CRP"],
            "pregnant": pregnant(sampled),
        }
    )


def public_evaluation_rows() -> pd.DataFrame:
    """public_rows of the pinned file."""
    return public_rows(_merged())


def new_cycle_participants() -> pd.DataFrame:
    """The 2021–2023 participants with a complete CBC and an age, which the demo
    seeds as new blood counts."""
    samples = _load_cycles(NEW_CYCLE_YEAR).dropna(subset=CBC_VARS + ["RIDAGEYR"])
    # The NHANES respondent number stands in for the laboratory's sample ID.
    return pd.DataFrame(
        {
            "sample_id": samples["SEQN"].astype(int),
            "sex": samples["RIAGENDR"],
            "age": samples["RIDAGEYR"],
            **{var: samples[var] for var in CBC_VARS},
        }
    )


def new_cycle_ferritin_and_crp() -> pd.DataFrame:
    """The 2021–2023 participants' ferritin and CRP (mg/L), keyed by sample ID.
    Kept apart from new_cycle_participants because the screening must never see
    them."""
    iron = _load_cycles(NEW_CYCLE_YEAR)[["SEQN", "LBXFER", "CRP"]]
    return iron.rename(columns={"SEQN": "sample_id"})


if __name__ == "__main__":
    import argparse

    from ml.training_cohort import (
        RUNS_PER_PATIENT,
        budget_directory,
        write_training_cohort,
    )

    parser = argparse.ArgumentParser(
        description="Save each hospital's cohort as the training cohort a SuperNode's"
        " data-path reads."
    )
    parser.add_argument("--out-dir", type=Path, default=Path("demo_data"))
    args = parser.parse_args()

    for partition_id, (cycle, rows) in enumerate(zip(CYCLES, cohorts(), strict=True)):
        # Each hospital's cohort folder, with its privacy budget's beside it.
        folder = args.out_dir / cycle / "cohort"
        write_training_cohort(
            rows[FEATURES + ["iron_deficient"]], folder, RUNS_PER_PATIENT
        )
        budget_directory(folder).mkdir(exist_ok=True)
        print(f"Saved partition {partition_id} ({cycle}) to {folder}")
