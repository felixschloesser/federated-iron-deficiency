"""The measurements behind the report's numbers: one module per table, each run
as `uv run python -m analysis.<module>` and printing its table.

They are measurements, not tests: most of their numbers have no failing value.
The two that are guarantees are tests (tests/quality/privacy/shared/test_planted_record.py,
tests/ml/test_against_training_alone.py), which train through analysis.simulation too.
Every module downloads the pinned NHANES revision once (ml/shared/dataset.py)."""
