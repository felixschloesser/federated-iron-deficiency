"""Where the model errs: by ferritin and inflammation, which it never sees.

The label follows WHO: iron deficient is ferritin below 15 ng/mL, or below 70
with inflammation (CRP above 5 mg/L). The model reads a CBC and age only, so
for the women labelled by the second rule alone it has to guess the
inflammation.

Per hospital: how many iron-deficient women carry the label by the inflammation
rule alone; the model's AUROC for all, for ferritin below 15 and for the
inflammation rule alone, each against the women who are not iron deficient; and
the share of each group the model flags at the hospital's own cut-off for 80%
sensitivity.

Predictions are for validation rows, pooled over 20 seeds, each with its own
split and run, so the test split is never read. Once without the noise per
record, once with it."""

import numpy as np
import numpy.typing as npt
import pandas as pd
import torch
from sklearn.metrics import roc_auc_score

from analysis.simulation import rounds
from ml.shared.cohort import (
    FEATURES,
    FERRITIN_CUTOFF,
    INFLAMED_FERRITIN_CUTOFF,
    INFLAMMATION_CRP,
    eligible,
    iron_deficient,
)
from ml.shared.dataset import CYCLES, cohorts, participants
from ml.shared.validation import evaluate, load_data, split_frames

SEEDS = range(20)
SENSITIVITY = 0.8

Flags = npt.NDArray[np.bool_]


def with_ferritin_and_crp(cycle: str, cohort: pd.DataFrame) -> pd.DataFrame:
    """The hospital's cohort, row for row, with each woman's ferritin and CRP,
    which the training cohort leaves out."""
    rows = participants(cycle).rename(columns={"age": "RIDAGEYR"})
    rows = rows[
        eligible(rows["gender"], rows["RIDAGEYR"])
        & ~rows["pregnant"]
        & rows[["LBXFER", "CRP"]].notna().all(axis=1)
    ].reset_index(drop=True)
    rows = rows.assign(
        iron_deficient=iron_deficient(rows["LBXFER"], rows["CRP"]).astype(int)
    )
    if not np.array_equal(
        rows[FEATURES + ["iron_deficient"]].to_numpy(dtype=np.float64),
        cohort[FEATURES + ["iron_deficient"]].to_numpy(dtype=np.float64),
    ):
        raise ValueError(f"{cycle}: the participants are not the cohort's rows")
    return rows


def groups(rows: pd.DataFrame) -> dict[str, Flags]:
    """Each group of women by ferritin and inflammation."""
    ferritin = rows["LBXFER"].to_numpy(dtype=np.float64)
    inflamed = rows["CRP"].to_numpy(dtype=np.float64) > INFLAMMATION_CRP
    low = ferritin < FERRITIN_CUTOFF
    middle = (ferritin >= FERRITIN_CUTOFF) & (ferritin < INFLAMED_FERRITIN_CUTOFF)
    high = ferritin >= INFLAMED_FERRITIN_CUTOFF
    return {
        "ferritin < 15 (deficient)": low,
        "ferritin 15-70, inflamed (deficient)": middle & inflamed,
        "ferritin 15-70, not inflamed": middle & ~inflamed,
        "ferritin >= 70, inflamed": high & inflamed,
        "ferritin >= 70, not inflamed": high & ~inflamed,
    }


def main() -> None:
    all_cohorts = cohorts()
    detailed = [
        with_ferritin_and_crp(cycle, cohort)
        for cycle, cohort in zip(CYCLES, all_cohorts, strict=True)
    ]
    for cycle, rows in zip(CYCLES, detailed, strict=True):
        members = groups(rows)
        deficient = int(rows["iron_deficient"].sum())
        by_inflammation = int(members["ferritin 15-70, inflamed (deficient)"].sum())
        print(
            f"{cycle}: {len(rows)} women, {(rows['CRP'] > INFLAMMATION_CRP).mean():.0%}"
            f" inflamed, {deficient} iron deficient, of whom {by_inflammation}"
            f" ({by_inflammation / deficient:.0%}) by the inflammation rule alone;"
            f" ferritin >= 70: {(rows['LBXFER'] >= INFLAMED_FERRITIN_CUTOFF).mean():.0%}"
        )

    for noisy in (False, True):
        aurocs: dict[tuple[str, str], list[float]] = {}
        flagged: dict[tuple[str, str], list[Flags]] = {}
        for seed in SEEDS:
            randomness = torch.Generator().manual_seed(seed) if noisy else None
            *_, last = rounds(all_cohorts, seed, randomness, split=seed)
            for cycle, cohort, rows in zip(CYCLES, all_cohorts, detailed, strict=True):
                held_out = split_frames(rows, seed).validation
                result = evaluate(last.average, load_data(cohort, seed=seed).validation)
                deficient = result.labels == 1
                cutoff = np.quantile(result.probabilities[deficient], 1 - SENSITIVITY)
                members = groups(held_out)
                aurocs.setdefault((cycle, "all"), []).append(result.auroc)
                for name, chosen in members.items():
                    flagged.setdefault((cycle, name), []).append(
                        result.probabilities[chosen] >= cutoff
                    )
                    if "(deficient)" in name:
                        compared = chosen | ~deficient
                        aurocs.setdefault((cycle, name), []).append(
                            roc_auc_score(
                                chosen[compared], result.probabilities[compared]
                            )
                        )
        print(f"\n{'With' if noisy else 'Without'} the noise per record:")
        for cycle in CYCLES:
            print(
                f"  {cycle}: AUROC "
                + ", ".join(
                    f"{name.removesuffix(' (deficient)')} {np.mean(values):.3f}"
                    for (hospital, name), values in aurocs.items()
                    if hospital == cycle
                )
            )
            print(
                "    flagged: "
                + "; ".join(
                    f"{name.removesuffix(' (deficient)')} {np.concatenate(flags).mean():.0%}"
                    for (hospital, name), flags in flagged.items()
                    if hospital == cycle
                )
            )


if __name__ == "__main__":
    main()
