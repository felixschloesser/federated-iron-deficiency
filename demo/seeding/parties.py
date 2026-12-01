"""Seed each party's web app for the demo: its accounts, and its records of the
chosen NHANES participants. Runs inside that party's Django project
(python -m demo.seed); the accounts share a known password."""

import csv
import math
from collections.abc import Hashable
from pathlib import Path
from typing import Any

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
from ml.cohort import CBC_VARS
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
def seed_practice(sample_ids: Rows, patients: Rows) -> list[str]:
    """Create the practice's general practitioner account and its stock of sample
    IDs, in the order drawn, and, the first time only, its patients, each named
    from their NHANES number."""
    from web.practice.models import Patient, SampleId

    user(GENERAL_PRACTITIONER, Role.GENERAL_PRACTITIONER)
    for row in sample_ids:
        SampleId.objects.get_or_create(value=str(int(row["sample_id"])))
    if not Patient.objects.exists():
        for row in patients:
            sex = RegisteredSex.of_nhanes(str(row["sex"]))
            Patient.objects.create(
                name=patient_name(int(row["seqn"]), sex),
                registered_sex=sex,
                age=int(float(row["age"])),
            )
    user("no-role", None)
    return [GENERAL_PRACTITIONER]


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
        # Already provided on an earlier start, so there is nothing to do.
        if [refusal.code for refusal in error.error_list] != ["unchanged"]:
            raise SystemExit(" ".join(error.messages)) from error
    return f"{summary}; training cohort provided"
