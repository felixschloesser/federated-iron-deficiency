"""The privacy budget's ledger and rounds on disk (ml/hospital/training_cohort.py):
what a crash in the middle of a write leaves behind."""

from pathlib import Path

import pytest

from ml.hospital.training_cohort import (
    LEDGER_FILE,
    ROUNDS_FILE,
    record_round,
    record_spent,
    rounds_trained,
    runs_charged,
)


def test_a_torn_last_line_is_not_a_charge(tmp_path: Path) -> None:
    """A charge is written before training starts, so a last line cut off before
    its newline belongs to a run that never trained: reading leaves it out."""
    (tmp_path / LEDGER_FILE).write_text("1 0.5 aaa\n2 0.5 bb")
    assert runs_charged(tmp_path) == {"aaa": {1}}


def test_a_charge_after_a_torn_line_does_not_merge_into_it(tmp_path: Path) -> None:
    (tmp_path / LEDGER_FILE).write_text("1 0.5 aaa\n2 0.5 bb")
    record_spent(tmp_path, 3, 0.5, ["ccc", "ddd"])
    assert runs_charged(tmp_path) == {"aaa": {1}, "ccc": {3}, "ddd": {3}}


def test_a_malformed_line_in_the_middle_is_corruption_and_raises(
    tmp_path: Path,
) -> None:
    (tmp_path / LEDGER_FILE).write_text("1 0.5 aaa\nbroken\n3 0.5 ccc\n")
    with pytest.raises(ValueError, match="unpack"):
        runs_charged(tmp_path)


def test_a_torn_last_round_is_not_a_round(tmp_path: Path) -> None:
    """A round is recorded before it trains, so a last line cut off before its
    newline is a round that never trained: counting leaves it out."""
    (tmp_path / ROUNDS_FILE).write_text("1\n1\n1")
    assert rounds_trained(tmp_path, 1) == 2


def test_a_round_after_a_torn_line_does_not_merge_into_it(tmp_path: Path) -> None:
    (tmp_path / ROUNDS_FILE).write_text("1\n1")
    record_round(tmp_path, 1)
    assert (tmp_path / ROUNDS_FILE).read_text() == "1\n1\n"
    assert rounds_trained(tmp_path, 1) == 2


def test_rounds_are_counted_per_run(tmp_path: Path) -> None:
    record_round(tmp_path, 1)
    record_round(tmp_path, 12)
    assert (rounds_trained(tmp_path, 1), rounds_trained(tmp_path, 2)) == (1, 0)
