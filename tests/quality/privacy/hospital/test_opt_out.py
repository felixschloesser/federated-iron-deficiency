"""A past patient's control over whether her record trains a model (the
report's issue C: U3)."""

from datetime import UTC, datetime

import pytest

from ml.cohort import CBC_VARS, MIN_PAST_PATIENTS
from tests.hospital.conftest import make_lab_records
from web.hospital.cohort.models import LabRecord
from web.hospital.lab.models import Sample


@pytest.mark.django_db
def test_an_opted_out_samples_lab_record_never_reaches_the_training_cohort() -> None:
    """Threat U3 (issue C). Pass: once its practice opted a sample out of
    training, the lab record of that sample is left out of the training cohort,
    and every other eligible record is in it."""
    make_lab_records(MIN_PAST_PATIENTS + 20, iron_deficient=20)
    opted_out = LabRecord.objects.order_by("pk").first()
    assert opted_out is not None
    Sample.objects.opt_out(
        practice=opted_out.sample.practice,
        sample_id=opted_out.sample.sample_id,
        now=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
    )

    cohort = LabRecord.objects.training_cohort()
    first_value = CBC_VARS[0]
    assert opted_out.cbc[first_value] not in set(cohort[first_value])
    assert len(cohort) == MIN_PAST_PATIENTS + 19
