"""The privacy budget's ledger on disk (ml/hospital/training_cohort.py): what a
crash in the middle of a write leaves behind."""

from pathlib import Path

import pytest

from ml.hospital.training_cohort import LEDGER_FILE, record_spent, runs_charged


def test_a_torn_last_line_is_not_a_charge(tmp_path: Path) -> None:
    """A charge is written before training starts, so a last line cut off before
    its newline belongs to a run that never trained: reading leaves it out."""
    (tmp_path / LEDGER_FILE).write_text("1 0.5 aaa\n2 0.5 bb")
    assert runs_charged(tmp_path) == {"aaa": {1}}


def test_a_charge_after_a_torn_line_does_not_merge_into_it(tmp_path: Path) -> None:
    (tmp_path / LEDGER_FILE).write_text("1 0.5 aaa\n2 0.5 bb")
    record_spent(tmp_path, 3, 0.5, "ccc")
    assert runs_charged(tmp_path) == {"aaa": {1}, "ccc": {3}}


def test_a_malformed_line_in_the_middle_is_corruption_and_raises(
    tmp_path: Path,
) -> None:
    (tmp_path / LEDGER_FILE).write_text("1 0.5 aaa\nbroken\n3 0.5 ccc\n")
    with pytest.raises(ValueError, match="unpack"):
        runs_charged(tmp_path)
