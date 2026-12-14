"""The laboratory's lab records and the training cohort the laboratory director
provides from them (features/hospital/training_cohort.feature)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pandas as pd
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Count, Q

from ml.cohort import (
    CBC_VARS,
    ELIGIBLE_AGES,
    FEATURES,
    FERRITIN_CUTOFF,
    INFLAMED_FERRITIN_CUTOFF,
    INFLAMMATION_CRP,
    MIN_PAST_PATIENTS,
    iron_deficient,
)
from ml.training_cohort import (
    RUNS_PER_PATIENT,
    budget_directory,
    remove_training_cohort,
    runs_charged,
    sha256,
    write_training_cohort,
)
from web.hospital.lab.models import Sample
from web.shared.accounts.models import User
from web.shared.vocabulary import RegisteredSex

# Below this count of either class the startup's code cannot train and validate
# on the cohort. A cohort of fewer than ml.cohort.MIN_PAST_PATIENTS is provided
# for validation only: the startup's code trains on none of it (ml/client_app.py).
MIN_PER_CLASS = 10


@dataclass(frozen=True)
class Summary:
    """What a training cohort would hold, as counts only, never records."""

    past_patients: int
    iron_deficient: int
    # Past patients who are eligible except for the CRP result the label needs;
    # they are left out.
    without_crp: int
    # Past patients who would be in it, but whose practice opted their sample
    # out of training; they are left out.
    opted_out: int
    # Past patients who would be in it, but whose lab records have trained in
    # RUNS_PER_PATIENT runs, all their privacy budget; they are left out.
    exhausted: int


# A lab record whose sample the practice that sent it has not opted out of
# training.
KEPT = Q(sample__opted_out=False)


class LabRecordQuerySet(models.QuerySet["LabRecord"]):
    def eligible(self) -> LabRecordQuerySet:
        """The past patients a training cohort holds, in the order the laboratory
        recorded them: eligible, with a complete CBC the practice screened, a
        ferritin and a CRP result. None is at the start of pregnancy, because
        the model learns only from CBCs like those it screens."""
        return self._eligible_but_for_crp_and_opt_out().filter(KEPT, crp__isnull=False)

    def _eligible_but_for_crp_and_opt_out(self) -> LabRecordQuerySet:
        return self.filter(
            registered_sex=RegisteredSex.FEMALE,
            age__range=ELIGIBLE_AGES,
            screened=True,
            ferritin__isnull=False,
            cbc__has_keys=CBC_VARS,
        ).order_by("pk")

    def summary(self, exhausted: Collection[int]) -> Summary:
        """The counts of a training cohort provided now, leaving out the lab
        records whose primary keys are `exhausted`."""
        with_crp = Q(crp__isnull=False)
        usable = ~Q(pk__in=exhausted)
        # The rule of ml.cohort.iron_deficient, written so the database can count it.
        deficient = Q(ferritin__lt=FERRITIN_CUTOFF) | Q(
            crp__gt=INFLAMMATION_CRP, ferritin__lt=INFLAMED_FERRITIN_CUTOFF
        )
        counts = self._eligible_but_for_crp_and_opt_out().aggregate(
            past_patients=Count("pk", filter=KEPT & with_crp & usable),
            iron_deficient=Count("pk", filter=KEPT & with_crp & usable & deficient),
            without_crp=Count("pk", filter=KEPT & ~with_crp),
            opted_out=Count("pk", filter=~KEPT & with_crp),
            exhausted=Count("pk", filter=KEPT & with_crp & ~usable),
        )
        return Summary(
            counts["past_patients"],
            counts["iron_deficient"],
            counts["without_crp"],
            counts["opted_out"],
            counts["exhausted"],
        )

    def training_cohort(self) -> pd.DataFrame:
        """The eligible past patients in the form the startup's code trains on:
        the 13 CBC values, age, and whether iron deficient, nothing else.
        Ferritin and CRP are used only to compute the label and never leave."""
        records = self.eligible().only("cbc", "age", "ferritin", "crp")
        rows = pd.DataFrame(
            [
                [*(record.cbc[var] for var in CBC_VARS), float(record.age)]
                for record in records
            ],
            columns=FEATURES,
            dtype="float64",
        )
        label = iron_deficient(
            pd.Series([record.ferritin for record in records], dtype="float64"),
            pd.Series([record.crp for record in records], dtype="float64"),
        )
        return rows.assign(iron_deficient=label.astype(int).to_numpy())


class LabRecord(models.Model):
    """A past patient's CBC and ferritin result, as the laboratory holds them:
    what it measured on one sample. The sample is the laboratory's own handle
    on the record, by the practice that sent it and the sample ID; it names no
    one, and it never enters a training cohort."""

    sample = models.OneToOneField(
        Sample, on_delete=models.PROTECT, related_name="lab_record"
    )
    registered_sex = models.CharField(max_length=6, choices=RegisteredSex.choices)
    age = models.PositiveSmallIntegerField()
    # The CBC values keyed by NHANES variable name (ml.cohort.CBC_VARS); a value
    # the analyser did not report is missing.
    cbc = models.JSONField()
    # None when no ferritin was measured.
    ferritin = models.FloatField(null=True, blank=True)
    # C-reactive protein, mg/L; None when none was measured.
    crp = models.FloatField(null=True, blank=True)
    # The practice's yes/no, by the shared rule: whether its CBC was screened.
    # Never the indication itself: this is all a training cohort needs of it.
    screened = models.BooleanField()

    objects = LabRecordQuerySet.as_manager()


class TrainingCohortManager(models.Manager["TrainingCohort"]):
    def provided(self) -> TrainingCohort | None:
        """The training cohort the startup's code may read, if one is provided."""
        return self.filter(withdrawn_at__isnull=True).first()

    def runs_by_record(self, charged: Mapping[str, set[int]]) -> dict[int, set[int]]:
        """By lab record: the training runs in `charged`, the ledger's runs by
        training cohort, charged to a training cohort that held it."""
        runs: dict[int, set[int]] = {}
        for digest, record in self.filter(sha256__in=charged).values_list(
            "sha256", "lab_records"
        ):
            if record is not None:
                runs.setdefault(record, set()).update(charged[digest])
        return runs

    def exhausted(self, directory: Path) -> set[int]:
        """The lab records that have trained in RUNS_PER_PATIENT runs, from the
        ledger beside the training cohort's folder `directory`: no training
        cohort holds them again."""
        return _exhausted(
            self.runs_by_record(runs_charged(budget_directory(directory)))
        )

    @transaction.atomic
    def provide(self, *, directory: Path, by: User, now: datetime) -> TrainingCohort:
        """Extract the training cohort from the lab records and make it the one
        the startup's code at this hospital reads, replacing any provided before.
        It leaves out the lab records that have trained in RUNS_PER_PATIENT
        runs, and allows as many runs as its most charged record has left."""
        charged = runs_charged(budget_directory(directory))
        runs = self.runs_by_record(charged)
        exhausted = _exhausted(runs)
        records = LabRecord.objects.exclude(pk__in=exhausted).eligible()
        rows = records.training_cohort()
        opted_out = LabRecord.objects.summary(exhausted).opted_out
        if rows.empty and LabRecord.objects.eligible().exists():
            # Too few of each class, but because every lab record has spent its
            # budget: that is the reason the director can act on.
            raise ValidationError(
                f"Every eligible past patient's lab record has trained in"
                f" {RUNS_PER_PATIENT} runs, its whole privacy budget; a training"
                " cohort can hold only lab records that arrive from now on.",
                code="budget_spent",
            )
        iron_deficient = int(rows["iron_deficient"].sum())
        refusals = [
            refusal
            for refusal in (
                _too_few(
                    iron_deficient,
                    MIN_PER_CLASS,
                    "iron-deficient past patients",
                    "too_few_iron_deficient",
                ),
                _too_few(
                    len(rows) - iron_deficient,
                    MIN_PER_CLASS,
                    "past patients who are not iron deficient",
                    "too_few_not_iron_deficient",
                ),
            )
            if refusal is not None
        ]
        if refusals:
            raise ValidationError(refusals)
        digest = sha256(rows)
        earlier = self.provided()
        if earlier is not None and earlier.sha256 == digest:
            raise ValidationError(
                "The lab records have not changed since this training cohort was"
                " provided.",
                code="unchanged",
            )
        if earlier is not None:
            earlier.withdraw(by=by, now=now)
        # Runs charged to this SHA-256 before count against it again in the
        # ledger, so only the records' runs on other training cohorts are taken.
        allowed = RUNS_PER_PATIENT - max(
            (
                len(runs.get(record, set()) - charged.get(digest, set()))
                for record in records.values_list("pk", flat=True)
            ),
            default=0,
        )
        cohort = self.create(
            sha256=digest,
            past_patients=len(rows),
            iron_deficient=iron_deficient,
            opted_out=opted_out,
            provided_at=now,
            provided_by=by,
        )
        cohort.lab_records.set(records)
        # Written last, so that if writing fails the transaction rolls back and
        # nothing above is recorded.
        write_training_cohort(rows, directory, allowed)
        return cohort

    @transaction.atomic
    def withdraw(self, *, directory: Path, by: User, now: datetime) -> TrainingCohort:
        """Withdraw the provided training cohort; from its next round, the
        startup's code at this hospital finds none."""
        provided = self.provided()
        if provided is None:
            raise ValidationError(
                "No training cohort is provided.", code="nothing_provided"
            )
        provided.withdraw(by=by, now=now)
        remove_training_cohort(directory)
        return provided


def _exhausted(runs: Mapping[int, set[int]]) -> set[int]:
    return {
        record for record, run_ids in runs.items() if len(run_ids) >= RUNS_PER_PATIENT
    }


def _too_few(count: int, minimum: int, what: str, code: str) -> ValidationError | None:
    if count >= minimum:
        return None
    return ValidationError(
        f"A training cohort needs at least {minimum} {what}; the lab records hold"
        f" {count}.",
        code=code,
    )


class TrainingCohort(models.Model):
    """A training cohort the laboratory director provided. It records the counts,
    the SHA-256 and which lab records it holds, never the rows. It is withdrawn
    when the director withdraws it or provides another."""

    sha256 = models.CharField(max_length=64)
    past_patients = models.PositiveIntegerField()
    iron_deficient = models.PositiveIntegerField()
    # How many past patients providing left out as opted out of training. Opting
    # out is one-way, so any more since are in this cohort but opted out.
    opted_out = models.PositiveIntegerField()
    # Which lab records it holds, so that the runs charged to it count against
    # each of them however often the director provides again.
    lab_records = models.ManyToManyField(LabRecord, related_name="+")
    provided_at = models.DateTimeField()
    provided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    # None while the startup's code may read it.
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="+",
        null=True,
        blank=True,
    )

    objects = TrainingCohortManager()

    class Meta:
        ordering = ("-provided_at", "-pk")
        constraints = (
            models.UniqueConstraint(
                models.Value(1),
                condition=Q(withdrawn_at__isnull=True),
                name="one_provided_training_cohort",
                violation_error_code="one_provided_training_cohort",
                violation_error_message="One training cohort is provided at a time.",
            ),
            models.CheckConstraint(
                condition=Q(withdrawn_at__isnull=True, withdrawn_by__isnull=True)
                | Q(withdrawn_at__isnull=False, withdrawn_by__isnull=False),
                name="withdrawn_by_someone",
                violation_error_code="withdrawn_by_someone",
                violation_error_message="A withdrawal records who and when.",
            ),
        )

    def __str__(self) -> str:
        return self.sha256

    @property
    def trains(self) -> bool:
        """Whether the startup's code at this hospital trains on this cohort.
        Below ml.cohort.MIN_PAST_PATIENTS the noise of training would not
        protect each past patient, so a smaller cohort only validates the
        released models the hospital fetches."""
        return self.past_patients >= MIN_PAST_PATIENTS

    def opted_out_since(self, summary: Summary) -> int:
        """How many of its past patients their practice opted out of training
        after it was provided, from the lab records' `summary`. They stay in it
        until the director provides again: nothing happens by itself, so one
        request cannot stop the hospital's training."""
        return summary.opted_out - self.opted_out

    @transaction.atomic
    def withdraw(self, *, by: User, now: datetime) -> None:
        self.withdrawn_at = now
        self.withdrawn_by = by
        self.save(update_fields=["withdrawn_at", "withdrawn_by"])
