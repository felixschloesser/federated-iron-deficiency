"""Seed each party's web app for the demo: its accounts, and its records of the
chosen NHANES participants. Runs inside that party's Django project
(python -m demo.seed); the accounts share a known password."""

import csv
import math
from collections.abc import Hashable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from web.practice.ordering.models import Patient

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from demo.seeding.accounts import (
    DATA_SCIENTIST,
    GENERAL_PRACTITIONER,
    LABORATORY_DIRECTOR,
    LABORATORY_STAFF,
    PASSWORD,
)
from demo.seeding.names import patient_name
from ml.shared.cohort import CBC_VARS
from web.shared.accounts.models import User
from web.shared.accounts.roles import Role
from web.shared.vocabulary import RegisteredSex

Rows = list[dict[Hashable, Any]]


def measured(value: object) -> float | None:
    """A value from a CSV or a table: None where it is blank or not a number."""
    if value is None or value == "":
        return None
    number = float(str(value))
    return None if math.isnan(number) else number


def read_rows(path: Path) -> Rows:
    with path.open(newline="") as file:
        return list(csv.DictReader(file))


def user(username: str, role: Role | None) -> User:
    account, created = User.objects.get_or_create(
        username=username, defaults={"role": role}
    )
    if created:
        account.set_password(PASSWORD)
        account.save()
    return account


@transaction.atomic
def seed_hospital(rows: Rows) -> list[str]:
    """Create the hospital's laboratory staff and director accounts, and what its
    analyser stand-in measures for each chosen participant."""
    from web.hospital.analyser.models import Participant

    user(LABORATORY_STAFF, Role.LABORATORY_STAFF)
    user(LABORATORY_DIRECTOR, Role.LABORATORY_DIRECTOR)
    for row in rows:
        Participant.objects.get_or_create(
            seqn=int(row["sample_id"]),
            defaults={
                "cbc": {var: float(row[var]) for var in CBC_VARS},
                "ferritin": float(row["LBXFER"]),
            },
        )
    user("no-role", None)  # An account with no role, to show login refusing it.
    return [LABORATORY_STAFF, LABORATORY_DIRECTOR]


@transaction.atomic
def seed_practice(
    sample_ids: Rows, patients: Rows, past_samples: Rows | None = None
) -> list[str]:
    """Create the practice's general practitioner account and its stock of sample
    IDs, in the order drawn, and, the first time only, its patients, each named
    from their NHANES number. `past_samples` (nhanes-download's past-samples.csv)
    names patients with a sample they sent their primary laboratory in the past,
    so the demo can show an opt-out of training reaching a training cohort."""
    from web.practice.ordering.models import Patient, SampleId

    user(GENERAL_PRACTITIONER, Role.GENERAL_PRACTITIONER)
    for row in sample_ids:
        SampleId.objects.get_or_create(value=str(int(row["sample_id"])))
    if not Patient.objects.exists():
        by_seqn = {}
        for row in patients:
            sex = RegisteredSex.of_nhanes(str(row["sex"]))
            by_seqn[int(row["seqn"])] = Patient.objects.create(
                name=patient_name(int(row["seqn"]), sex),
                registered_sex=sex,
                age=int(float(row["age"])),
            )
        seed_past_samples(past_samples or [], by_seqn)
    user("no-role", None)
    return [GENERAL_PRACTITIONER]


# A past sample was collected long before the demo runs, at the same time on
# every seed, so every seed tells the same story.
COLLECTED = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)


def seed_past_samples(rows: Rows, by_seqn: dict[int, "Patient"]) -> None:
    """Give the named patients their past sample at the primary laboratory, its
    CBC ordered and reported back then. The laboratory confirmed the order, so
    the sample's opt-out of training can follow it
    (web/practice/ordering/models.py's Sample.objects.awaiting_opt_out); the report
    holds no values, which stay at the hospital."""
    if not rows:
        return
    from web.practice.ordering.models import (
        ClinicalIndication,
        Laboratory,
        LabReport,
        Order,
        Sample,
        SampleId,
    )
    from web.shared.vocabulary import Test

    laboratory = Laboratory.objects.primary()
    if laboratory is None:
        raise SystemExit(
            "Seeding past samples needs a primary laboratory (add_laboratory"
            " --primary first): each past sample was sent to it."
        )
    for row in rows:
        patient = by_seqn.get(int(row["seqn"]))
        if patient is None:
            raise SystemExit(
                "The past samples name a patient the patients do not:"
                " write the extracts again (demo/nhanes.py)."
            )
        sample = Sample.objects.create(
            patient=patient,
            sample_id=SampleId.objects.create(value=str(row["sample_id"])),
            collected_at=COLLECTED,
            laboratory=laboratory,
        )
        order = Order.objects.create(
            sample=sample,
            test=Test.CBC,
            indication=ClinicalIndication.SUSPECTED_ANAEMIA,
            registered_sex=patient.registered_sex,
            age=patient.age,
            ordered_at=COLLECTED,
            confirmed_at=COLLECTED,
        )
        LabReport.objects.create(
            order=order,
            results={},
            ferritin_suggested=False,
            released_at=COLLECTED,
            fetched_at=COLLECTED,
        )


@transaction.atomic
def seed_startup() -> list[str]:
    """Create the startup's data scientist account; the startup holds no
    patients."""
    user(DATA_SCIENTIST, Role.DATA_SCIENTIST)
    user("no-role", None)
    return [DATA_SCIENTIST]


def seed_lab_records(csv_path: Path, provide: bool) -> str:
    """Seed the hospital's lab records from nhanes-download's CSV if it has none
    yet. With `provide`, the laboratory director then provides the training
    cohort, as on the Training cohort page."""
    from web.hospital.cohort.models import LabRecord, TrainingCohort
    from web.hospital.lab.models import Practice, Sample

    with transaction.atomic():
        if not LabRecord.objects.exists():
            practices = list(Practice.objects.order_by("name"))
            if not practices:
                raise SystemExit(
                    "Seeding lab records needs a practice the hospital works with"
                    " (add_practice first): each past sample was sent by one."
                )
            rows = read_rows(csv_path)
            # Each past record is of a sample of its own, the hospital's
            # practices taking turns as its sender.
            samples = Sample.objects.bulk_create(
                Sample(
                    practice=practices[number % len(practices)],
                    sample_id=f"past-{number + 1}",
                )
                for number in range(len(rows))
            )
            LabRecord.objects.bulk_create(
                LabRecord(
                    sample=sample,
                    registered_sex=RegisteredSex.of_nhanes(str(row["sex"])),
                    age=int(float(row["age"])),
                    cbc={
                        var: value
                        for var in CBC_VARS
                        if (value := measured(row[var])) is not None
                    },
                    ferritin=measured(row["LBXFER"]),
                    crp=measured(row["CRP"]),
                    # A CBC at the start of pregnancy is not screened: the one
                    # indication NHANES lets us tell apart.
                    screened=str(row["pregnant"]) != "True",
                )
                for sample, row in zip(samples, rows, strict=True)
            )
    summary = f"{LabRecord.objects.count()} lab records"
    if not provide:
        return summary
    director = User.objects.filter(role=Role.LABORATORY_DIRECTOR).first()
    if director is None:
        raise SystemExit("Providing needs the laboratory director (seeded first).")
    try:
        TrainingCohort.objects.provide(
            directory=settings.TRAINING_COHORT_DIR, by=director, now=timezone.now()
        )
    except ValidationError as error:
        # Already provided on an earlier start, or every lab record has spent its
        # budget in earlier runs: either way there is nothing new to provide.
        if [refusal.code for refusal in error.error_list] not in (
            ["unchanged"],
            ["budget_spent"],
        ):
            raise SystemExit(" ".join(error.messages)) from error
    return f"{summary}; training cohort provided"
