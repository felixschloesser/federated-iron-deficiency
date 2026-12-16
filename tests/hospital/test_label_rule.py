"""The iron-deficiency rule is written three times (ml/shared/cohort.py, the
database count in LabRecordQuerySet.summary, and the IRON_DEFICIENCY cutoffs the
cohort page shows); these tests fail if one drifts from the others."""

import pytest

from ml.shared.cohort import (
    FERRITIN_CUTOFF,
    INFLAMED_FERRITIN_CUTOFF,
    INFLAMMATION_CRP,
)
from tests.hospital.conftest import make_lab_records

pytestmark = pytest.mark.django_db

# (ferritin, CRP) at and around each cutoff, and an inflamed record.
AROUND_CUTOFFS = [
    (14.9, 1.0),
    (15.0, 1.0),
    (15.1, 1.0),
    (40.0, INFLAMMATION_CRP),
    (40.0, INFLAMMATION_CRP + 0.1),
    (69.9, 12.0),
    (70.0, 12.0),
    (70.1, 12.0),
    (200.0, 12.0),
]


def test_the_summary_counts_the_iron_deficient_the_training_label_marks() -> None:
    """Pass: on records at and around each cutoff, the count of iron-deficient
    past patients the page shows equals the sum of the training cohort's label."""
    from web.hospital.cohort.models import LabRecord

    for ferritin, crp in AROUND_CUTOFFS:
        make_lab_records(1, ferritin=ferritin, crp=crp)
    label = LabRecord.objects.training_cohort()["iron_deficient"]
    assert len(label) == len(AROUND_CUTOFFS)
    assert 0 < label.sum() < len(label)
    assert LabRecord.objects.summary(set()).iron_deficient == label.sum()


def test_the_page_shows_the_cutoffs_the_label_uses() -> None:
    from web.hospital.cohort.models import IRON_DEFICIENCY

    assert IRON_DEFICIENCY == {
        "ferritin": FERRITIN_CUTOFF,
        "inflamed_ferritin": INFLAMED_FERRITIN_CUTOFF,
        "crp": INFLAMMATION_CRP,
    }
