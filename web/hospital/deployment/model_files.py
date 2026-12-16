"""Screening models as files in the hospital's folder: storing a fetched final
model with this hospital's local validation, and what the
laboratory director sees of each. A file missing any part is treated as
unreadable (features/hospital/deployment.feature)."""

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd
import torch
from django.db.models import TextChoices
from django.utils import formats, timezone

from ml.shared.final_model import (
    MISSING_PART_ERRORS,
    fitting_weights,
    load_contents,
    model_file_path,
    model_file_paths,
    write_contents,
)
from ml.shared.validation import auroc, confusion_matrices

# The four cells of a confusion matrix, under the names the file uses.
CELLS = ("true_positives", "false_negatives", "false_positives", "true_negatives")


def model_name(stored_at: datetime) -> str:
    """The name the laboratory director knows a model by: when it arrived."""
    return f"Screening model of {formats.date_format(timezone.localtime(stored_at), 'j M Y, H:i')}"


@dataclass(frozen=True)
class Ratio:
    """A part of a whole, shown with both counts, as in "7 of 10"."""

    part: int
    whole: int

    def __str__(self) -> str:
        return f"{self.part} of {self.whole}"

    def reaches(self, percent: int) -> bool:
        """Whether the share is at least `percent`, compared exactly in counts."""
        return self.part * 100 >= percent * self.whole

    @property
    def percent(self) -> str | None:
        """The share as a whole percentage; None when there is no whole."""
        return f"{self.part / self.whole:.0%}" if self.whole else None

    @property
    def interval(self) -> str | None:
        """The share's 95% confidence interval in whole percentages, such as
        "40–89%"; None when there is no whole."""
        if not self.whole:
            return None
        # Wilson's score interval: unlike the share ± 1.96 standard errors, it
        # stays within 0–100% and does not collapse to a point at 0 of 10 or
        # 10 of 10.
        z_squared = 1.96**2
        share = self.part / self.whole
        centre = (share + z_squared / (2 * self.whole)) / (1 + z_squared / self.whole)
        half = (
            math.sqrt(
                share * (1 - share) / self.whole + z_squared / (4 * self.whole**2)
            )
            * 1.96
            / (1 + z_squared / self.whole)
        )
        lower, upper = max(centre - half, 0.0), min(centre + half, 1.0)
        return f"{lower * 100:.0f}–{upper * 100:.0f}%"


@dataclass(frozen=True)
class LocalValidationAt:
    """A screening model's local validation at one threshold: its confusion
    matrix on the validation split, which picks the threshold, and on the test
    split, which the measures below report: rows the threshold was not picked
    on, so they show how it does on past patients it was not tuned to."""

    threshold: float
    validation_counts: dict[str, int]
    counts: dict[str, int]

    def count(self, cell: str) -> int:
        return self.counts[cell]

    @property
    def validation_sensitivity(self) -> "Ratio":
        """The share of the validation split's iron-deficient past patients it
        suggests ferritin for: what a target sensitivity is compared with."""
        found = self.validation_counts["true_positives"]
        return Ratio(found, found + self.validation_counts["false_negatives"])

    # The laboratory's measures of how well a method detects disease (WHO LQMS
    # 3-3, p. 40), each kept as the counts it comes from.
    @property
    def sensitivity(self) -> "Ratio":
        found = self.count("true_positives")
        return Ratio(found, found + self.count("false_negatives"))

    @property
    def specificity(self) -> "Ratio":
        cleared = self.count("true_negatives")
        return Ratio(cleared, cleared + self.count("false_positives"))

    @property
    def suggested_without(self) -> "Ratio":
        """Past patients without iron deficiency it suggests ferritin for: the
        cost of the sensitivity."""
        alarmed = self.count("false_positives")
        return Ratio(alarmed, alarmed + self.count("true_negatives"))

    @property
    def positive_predictive_value(self) -> "Ratio":
        found = self.count("true_positives")
        return Ratio(found, found + self.count("false_positives"))

    @property
    def negative_predictive_value(self) -> "Ratio":
        cleared = self.count("true_negatives")
        return Ratio(cleared, cleared + self.count("false_negatives"))


def auroc_bounds(area: float, counts: LocalValidationAt) -> tuple[float, float]:
    """An AUROC's 95% confidence interval from the sizes of the two groups in
    `counts`. Neither group is ever empty: providing refuses a training cohort
    with a split of one class (web/hospital/cohort/models.py)."""
    deficient = counts.count("true_positives") + counts.count("false_negatives")
    other = counts.count("true_negatives") + counts.count("false_positives")
    # Hanley and McNeil's standard error (Radiology 1982;143:29–36) needs only
    # the AUROC and the two groups' sizes, which is all the file holds.
    q1, q2 = area / (2 - area), 2 * area**2 / (1 + area)
    error = math.sqrt(
        (
            area * (1 - area)
            + (deficient - 1) * (q1 - area**2)
            + (other - 1) * (q2 - area**2)
        )
        / (deficient * other)
    )
    return max(area - 1.96 * error, 0.0), min(area + 1.96 * error, 1.0)


def auroc_interval(area: float, counts: LocalValidationAt) -> str:
    """An AUROC's 95% confidence interval as shown, such as "0.68–1.00"."""
    lower, upper = auroc_bounds(area, counts)
    return f"{lower:.2f}–{upper:.2f}"


class Verification(TextChoices):
    """How a screening model's AUROC here compares with the AUROC on public data
    the startup sends with it: the laboratory's check of a claimed performance
    (WHO LQMS 3-3, p. 40). It informs the director and blocks nothing."""

    AS_CLAIMED = "as_claimed", "Performs here as on public data"
    WORSE_HERE = "worse_here", "Performs worse here than on public data"
    BETTER_HERE = "better_here", "Performs better here than on public data"


def verification(
    local_auroc: float, public_auroc: float, counts: LocalValidationAt
) -> Verification:
    """Whether the AUROC on public data lies within the 95% confidence interval
    of the AUROC here, or above or below it."""
    lower, upper = auroc_bounds(local_auroc, counts)
    if public_auroc > upper:
        return Verification.WORSE_HERE
    if public_auroc < lower:
        return Verification.BETTER_HERE
    return Verification.AS_CLAIMED


@dataclass(frozen=True)
class ScreeningModel:
    """A screening model as read from its file; a file missing any part gives no
    screening model."""

    state_dict: dict[str, torch.Tensor]
    run_id: str
    stored_at: datetime
    # The AUROC on public data the startup sent; no hospital's own metrics.
    public_auroc: float
    local_auroc: float
    # One row per distinct score of the validation split, lowest first.
    local_validation: list[LocalValidationAt]

    @property
    def name(self) -> str:
        return model_name(self.stored_at)

    def at_target(self, percent: int) -> LocalValidationAt:
        """The local validation at the highest threshold whose sensitivity on the
        validation split reaches `percent`: the fewest ferritin suggestions that
        still find that share of the iron-deficient past patients there. The
        thresholds are the validation split's own scores, so the highest one
        reaching the target is unique, and the lowest finds them all
        (read_screening_model checks), so one always reaches it. Its measures are
        the test split's, so the sensitivity there can fall short of `percent`."""
        return max(
            (
                row
                for row in self.local_validation
                if row.validation_sensitivity.reaches(percent)
            ),
            key=lambda row: row.threshold,
        )

    @property
    def local_auroc_interval(self) -> str:
        """The 95% confidence interval of the AUROC on this hospital's past patients."""
        # Every threshold's counts cover the same past patients, so any row
        # gives the group sizes.
        return auroc_interval(self.local_auroc, self.local_validation[0])

    @property
    def verification(self) -> Verification:
        return verification(
            self.local_auroc, self.public_auroc, self.local_validation[0]
        )


def read_screening_model(data: bytes) -> ScreeningModel | None:
    """Read a screening model from its file's bytes; None if the file is
    unreadable, lacks a part, or its weights do not fit the network."""
    contents = load_contents(data)
    if contents is None:
        return None
    try:
        local_validation = [
            LocalValidationAt(
                float(threshold),
                {cell: int(counts["validation"][cell]) for cell in CELLS},
                {cell: int(counts["test"][cell]) for cell in CELLS},
            )
            for threshold, counts in sorted(contents["confusion_matrices"].items())
        ]
        if not local_validation:
            return None
        # The lowest threshold is the validation split's lowest score, so it
        # suggests ferritin for every iron-deficient past patient there, of
        # whom there are some; the test split has both groups too, which its
        # AUROC's interval divides by.
        lowest = local_validation[0]
        if (
            not lowest.validation_sensitivity.part
            == lowest.validation_sensitivity.whole
            > 0
        ):
            return None
        if not (lowest.sensitivity.whole > 0 and lowest.specificity.whole > 0):
            return None
        return ScreeningModel(
            state_dict=fitting_weights(contents["state_dict"]),
            run_id=str(int(contents["run_id"])),
            stored_at=datetime.fromisoformat(contents["stored_at"]),
            public_auroc=float(contents["public_auroc"]),
            local_auroc=float(contents["local_auroc"]),
            local_validation=local_validation,
        )
    except MISSING_PART_ERRORS:
        return None


def screening_models(directory: Path) -> list[ScreeningModel]:
    """Every readable screening model in the hospital's folder, newest first."""
    if not directory.is_dir():
        return []
    files = [
        file
        for path in model_file_paths(directory)
        if (file := read_screening_model(path.read_bytes())) is not None
    ]
    return sorted(files, key=lambda file: file.stored_at, reverse=True)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_stored(directory: Path, run_id: str) -> tuple[ScreeningModel, str] | None:
    """The screening model of run `run_id` in the folder, with the SHA-256 of the
    bytes it was read from; None if there is no readable one. Hashing the bytes
    already read, rather than the file again, keeps the hash true to the model
    returned even if the file changes meanwhile."""
    path = model_file_path(directory, run_id)
    if not path.is_file():
        return None
    data = path.read_bytes()
    file = read_screening_model(data)
    return None if file is None else (file, sha256(data))


def store_fetched(
    directory: Path,
    *,
    run_id: int,
    state_dict: dict[str, torch.Tensor],
    cohort: pd.DataFrame,
    public_auroc: float,
    stored_at: datetime,
) -> Path:
    """Store a fetched screening model with this
    hospital's local validation on the training cohort. `public_auroc` is the
    AUROC on public data the startup sent; no other hospital's metrics are stored. A model
    fetched again keeps its stored file; other weights under a stored run ID
    raise FileExistsError."""
    path = model_file_path(directory, run_id)
    if path.exists():
        stored = read_screening_model(path.read_bytes())
        same = (
            stored is not None
            and stored.state_dict.keys() == state_dict.keys()
            and all(
                torch.equal(stored.state_dict[name], state_dict[name])
                for name in state_dict
            )
        )
        if not same:
            raise FileExistsError(f"{path} holds other weights.")
        return path
    write_contents(
        path,
        {
            "state_dict": state_dict,
            "run_id": run_id,
            "stored_at": stored_at.isoformat(),
            "public_auroc": public_auroc,
            "confusion_matrices": confusion_matrices(state_dict, cohort),
            "local_auroc": auroc(state_dict, cohort),
        },
    )
    return path
