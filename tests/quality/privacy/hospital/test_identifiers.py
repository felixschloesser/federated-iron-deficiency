"""Nothing the hospital stores or hands the startup's code names a patient (the
report's I1 and I3, which do not apply while these tests hold)."""

from pathlib import Path

import pytest
from django.db import models
from django.utils import timezone

from ml.shared.cohort import FEATURES
from tests.hospital.conftest import (
    found_cohort,
    make_lab_records,
    make_laboratory_director,
)
from web.hospital.cohort.models import LabRecord, TrainingCohort
from web.hospital.lab.models import Sample, TestRequest


@pytest.mark.parametrize(
    ("model", "fields"),
    [
        # Of the patient, only registered sex and age, copied at ordering.
        (
            TestRequest,
            {
                "id",
                "sample",
                "test",
                "screened",
                "registered_sex",
                "age",
                "sample_age_hours",
                # When the order arrived: with the sample's age, the collection
                # time to the hour, which the laboratory sees anyway.
                "arrived_at",
                "analysed_at",
                "results",
                "screening_result",
                "screened_by",
                "report_acknowledged_at",
            },
        ),
        # Whether the practice opted the sample out of training, and not when:
        # a patient's samples are opted out together, so the time would say
        # which samples are one patient's.
        (Sample, {"id", "practice", "sample_id", "opted_out"}),
        (
            LabRecord,
            {
                "id",
                "sample",
                "registered_sex",
                "age",
                "cbc",
                "ferritin",
                "crp",
                "screened",
            },
        ),
    ],
)
def test_the_hospital_stores_nothing_that_names_a_patient(
    model: type[models.Model], fields: set[str]
) -> None:
    """Threat I1 (does not apply while this holds). Pass: the hospital's
    records about patients have exactly these fields, none naming a patient; a
    new field fails this until it is added here on purpose."""
    assert {field.name for field in model._meta.concrete_fields} == fields


@pytest.mark.django_db
def test_the_training_cohort_holds_no_identifier(tmp_path: Path) -> None:
    """Threat I3 (does not apply while this holds), in the training cohort the
    startup's code reads. Pass: a provided training cohort's columns are the CBC
    values, age and the label, nothing else."""
    make_lab_records(520, iron_deficient=20)
    TrainingCohort.objects.provide(
        directory=tmp_path,
        by=make_laboratory_director("director"),
        now=timezone.now(),
    )
    cohort = found_cohort(tmp_path)
    assert cohort is not None
    assert list(cohort.columns) == [*FEATURES, "iron_deficient"]
