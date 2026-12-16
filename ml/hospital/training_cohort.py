"""The training cohort as files on disk (features/hospital/training_cohort.feature).

The hospital's web app writes the training cohort when the laboratory director
provides it; the ClientApp, the startup's code running at the hospital, reads
it. A folder holds at most one training cohort, in a subfolder named after its
SHA-256, and none once it is withdrawn. This module does not import Flower, so
the hospital's web app can write the one Parquet file the ClientApp reads using
only pandas.

Beside the training cohort's folder, never in it, lies the privacy budget's
ledger: the training runs the ClientApp charged, each to every lab record of
the training cohort it read, by the record's key. The ClientApp's charge is
the one place that decides whether a run may train; the web app reads the
ledger only to leave out of the next training cohort the lab records that have
trained in RUNS_PER_PATIENT runs. Providing or withdrawing a training cohort
replaces what is in the cohort's folder and leaves the ledger alone."""

import fcntl
import hashlib
import math
import os
import shutil
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pandas as pd

# The file in a training cohort's folder: its rows.
COHORT_FILE = "cohort.parquet"
# The privacy budget's ledger: a line per training run and lab record it
# trained, its run ID, the epsilon it spent and the record's key
# (ml.shared.validation.row_keys).
LEDGER_FILE = "spent"
# The rounds each run trained at this hospital: a line, the run ID, per round.
# Flower's state, where the ClientApp could count them, is lost when a
# SuperNode restarts.
ROUNDS_FILE = "rounds"
# The file in the ledger's folder that serialises whoever reads the ledger to
# act on it, across processes.
LOCK_FILE = "lock"
# The promise: whatever someone suspects about whether a lab record was used,
# the weights a hospital sends can raise those odds at most tenfold: an epsilon
# of ln 10 at ml.hospital.training.DELTA, except with probability about delta
# per run. It protects a lab record, one sample, and not the count of records
# each update states (num-examples), which FedAvg needs.
LIFETIME_BUDGET = math.log(10)
# The runs the promise covers, each spending an equal share of it: one training
# and one retraining. Developing and tuning the model belongs on public data.
RUNS_PER_PATIENT = 2
RUN_BUDGET = LIFETIME_BUDGET / RUNS_PER_PATIENT


class TrainingCohortUnavailable(RuntimeError):
    """Raised when the ClientApp has no usable training cohort this round."""


def sha256(rows: pd.DataFrame) -> str:
    """The cohort's SHA-256, taken over its rows as CSV, so the same rows always
    give the same hash."""
    return hashlib.sha256(rows.to_csv(index=False).encode()).hexdigest()


def training_cohorts(directory: Path) -> list[Path]:
    """The training cohorts in `directory`. A folder whose name starts with a dot
    is still being written and is skipped."""
    if not directory.is_dir():
        return []
    return [
        path
        for path in directory.iterdir()
        if path.is_dir() and not path.name.startswith(".")
    ]


def write_training_cohort(rows: pd.DataFrame, directory: Path) -> str:
    """Make `rows` the only training cohort in `directory`, and return its
    SHA-256. The cohort is written to a dot folder
    first and then renamed, so a reader never sees half a cohort."""
    digest = sha256(rows)
    directory.mkdir(parents=True, exist_ok=True)
    staging = directory / f".{digest}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    rows.to_parquet(staging / COHORT_FILE, index=False)
    staging.rename(directory / digest)
    remove_training_cohort(directory, keep=digest)
    return digest


def remove_training_cohort(directory: Path, keep: str | None = None) -> None:
    """Remove every training cohort in `directory` except `keep`."""
    for path in training_cohorts(directory):
        if path.name != keep:
            shutil.rmtree(path)


def read_training_cohort(
    directory: Path, noted: str | None
) -> tuple[str, pd.DataFrame]:
    """The training cohort in `directory`: its SHA-256 and its rows.

    `noted` is the SHA-256 the run read in an earlier round, or None in its
    first round. A run must train on one training cohort throughout, so if the
    cohort was withdrawn or replaced since, the round fails."""
    found = training_cohorts(directory)
    if not found:
        raise TrainingCohortUnavailable(
            "This hospital has no training cohort: its laboratory director has"
            " not provided one, or withdrew it."
        )
    if len(found) > 1 or (noted is not None and found[0].name != noted):
        raise TrainingCohortUnavailable(
            "The training cohort changed during this run: the laboratory director"
            " provided another."
        )
    (training_cohort,) = found
    return training_cohort.name, pd.read_parquet(training_cohort / COHORT_FILE)


def budget_directory(cohort_directory: Path) -> Path:
    """The folder of the hospital's privacy budget's ledger: `budget`, beside the
    training cohort's folder, so the ClientApp finds it from the data-path it
    already has."""
    return cohort_directory.parent / "budget"


@contextmanager
def ledger_locked(directory: Path) -> Iterator[None]:
    """Hold the ledger in `directory` for one process: a charge from its read to
    its write, so two charges never act on a ledger the other is about to
    change. flock is POSIX only; the project runs on macOS and Linux."""
    with (directory / LOCK_FILE).open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def runs_charged(directory: Path) -> dict[str, set[int]]:
    """The training runs charged at this hospital, by the key of each lab record
    they trained, from the ledger in `directory`; none if no run has trained
    yet. A last line without its newline is a charge cut off by a crash and is
    left out. A malformed line elsewhere is corruption and raises."""
    charged: dict[str, set[int]] = {}
    for line in complete_lines(directory / LEDGER_FILE):
        run_id, _, key = line.split()
        charged.setdefault(key, set()).add(int(run_id))
    return charged


def complete_lines(path: Path) -> list[str]:
    """The lines of the append-only file `path`, none if it does not exist. Every
    write ends in a newline, so what follows the last newline is torn, and left
    out."""
    if not path.exists():
        return []
    return path.read_text().rpartition("\n")[0].splitlines()


def append_lines(path: Path, lines: Iterable[str]) -> None:
    """Append `lines` to `path` in one write, first cutting off a torn last line
    (see complete_lines), so the new lines neither merge into it nor leave it in
    the middle of the file as corruption. The caller holds ledger_locked."""
    if path.exists():
        earlier = path.read_text()
        if not earlier.endswith("\n") and earlier:
            # The files are ASCII, so characters are bytes.
            os.truncate(path, earlier.rfind("\n") + 1)
    with path.open("a") as file:
        file.write("".join(f"{line}\n" for line in lines))


def rounds_trained(directory: Path, run_id: int) -> int:
    """How many rounds of run `run_id` have trained at this hospital, from the
    rounds file in `directory`."""
    return complete_lines(directory / ROUNDS_FILE).count(str(run_id))


def record_round(directory: Path, run_id: int) -> None:
    """Add a round of run `run_id` to the rounds file in `directory`. The caller
    holds ledger_locked."""
    append_lines(directory / ROUNDS_FILE, [str(run_id)])


def record_spent(
    directory: Path, run_id: int, epsilon: float, keys: Iterable[str]
) -> None:
    """Add a run's epsilon on each lab record of `keys` to the ledger in
    `directory`. The folder must exist: the hospital brings it, so a ledger
    missing its folder fails the round rather than be kept where the next run
    does not look. A crash mid-write can leave some records charged to a run
    that never trained: that errs on the safe side, for the budget is spent,
    not saved. The caller holds ledger_locked."""
    append_lines(
        directory / LEDGER_FILE, (f"{run_id} {epsilon!r} {key}" for key in keys)
    )


if __name__ == "__main__":
    import argparse

    from ml.shared.cohort import FEATURES
    from ml.shared.dataset import CYCLES, cohorts

    parser = argparse.ArgumentParser(
        description="Save each hospital's cohort as the training cohort a SuperNode's"
        " data-path reads."
    )
    parser.add_argument("--out-dir", type=Path, default=Path("demo_data"))
    args = parser.parse_args()

    for partition_id, (cycle, rows) in enumerate(zip(CYCLES, cohorts(), strict=True)):
        # Each hospital's cohort folder, with its privacy budget's beside it.
        folder = args.out_dir / cycle / "cohort"
        write_training_cohort(rows[FEATURES + ["iron_deficient"]], folder)
        budget_directory(folder).mkdir(exist_ok=True)
        print(f"Saved partition {partition_id} ({cycle}) to {folder}")
