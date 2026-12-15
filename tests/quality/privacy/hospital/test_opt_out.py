"""A past patient's control over whether her record trains a model (the
report's R5: U3)."""

import pytest

from ml.shared.cohort import CBC_VARS, FEATURES
from tests.hospital.conftest import make_lab_records
from web.hospital.cohort.models import LabRecord
from web.hospital.lab.models import Sample

RECORDS = 520


@pytest.mark.django_db
def test_an_opted_out_samples_lab_record_never_reaches_the_training_cohort() -> None:
    """Threat U3 (R5). Pass: once its practice opted a sample out of training,
    the lab record of that sample is left out of the training cohort, and every
    other eligible record is in it."""
    make_lab_records(RECORDS, iron_deficient=20)
    opted_out = LabRecord.objects.order_by("pk").first()
    assert opted_out is not None
    Sample.objects.opt_out(
        practice=opted_out.sample.practice,
        sample_id=opted_out.sample.sample_id,
    )

    cohort = LabRecord.objects.training_cohort()
    # The cohort holds no identifier, so the record is found by its whole row:
    # each made-up CBC differs.
    its_row = (*(opted_out.cbc[var] for var in CBC_VARS), float(opted_out.age))
    assert its_row not in set(cohort[FEATURES].itertuples(index=False, name=None))
    assert len(cohort) == RECORDS - 1
