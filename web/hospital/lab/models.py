"""The hospital's samples and the practices it works with
(features/hospital/lab.feature)."""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path
from typing import TypedDict

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Exists, OuterRef
from django_stubs_ext import WithAnnotations

from ml.shared.cohort import CBC_VARS, ELIGIBLE_AGES
from web.hospital.analyser import port as analyser
from web.hospital.deployment.models import (
    DeployedScreeningModel,
    Deployment,
    NoUsableModel,
)
from web.shared.parsing import once_each, parsed
from web.shared.registry import RegisteredCaller, RegisteredCallerManager
from web.shared.vocabulary import Gender, Test


class ScreeningResult(models.TextChoices):
    """What screening records of a CBC: the model's decision; not screened, for a
    CBC the screening does not cover (without saying why); or screening failed,
    when no deployed screening model was usable or the CBC lacked a value."""

    FERRITIN_SUGGESTED = "ferritin_suggested", "Ferritin suggested"
    FERRITIN_NOT_SUGGESTED = "ferritin_not_suggested", "Ferritin not suggested"
    NOT_SCREENED = "not_screened", "Not screened"
    SCREENING_FAILED = "screening_failed", "Screening failed"


class Practice(RegisteredCaller):
    """A practice the hospital works with. Its name never changes, and its app
    calls as the name's slug."""

    objects = RegisteredCallerManager["Practice"]()

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=["slug"],
                name="one_practice_per_slug",
                violation_error_code="slug_taken",
                violation_error_message="Another practice's name has this slug.",
            ),
        )


class SampleManager(models.Manager["Sample"]):
    @transaction.atomic
    def opt_out(self, *, practice: Practice, sample_id: str) -> Sample:
        """Record that `practice` opted its sample out of training: what was
        measured on it stays out of every training cohort provided from now on.
        The practice names the sample, never the patient who asked, and no time
        is kept: a patient's samples are opted out together, so the time would
        say which samples are one patient's. Raises ValidationError if the
        practice sent no such sample."""
        sample = self.filter(practice=practice, sample_id=sample_id).first()
        if sample is None:
            raise ValidationError(
                {
                    "sample_id": ValidationError(
                        "This practice sent no sample with this sample ID.",
                        code="unknown_sample",
                    )
                }
            )
        if not sample.opted_out:
            sample.opted_out = True
            sample.save(update_fields=["opted_out"])
        return sample


class Sample(models.Model):
    """A sample, identified by the sample ID on its label together with the
    practice that sent it, because two practices may use the same sample ID. It
    arrives with its lab order; a later test on it is measured on the stored
    sample."""

    practice = models.ForeignKey(
        Practice, on_delete=models.PROTECT, related_name="samples"
    )
    sample_id = models.CharField(max_length=20)
    # Whether its practice opted it out of training; never when.
    opted_out = models.BooleanField(default=False)

    objects = SampleManager()

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=["practice", "sample_id"], name="one_sample_per_practice"
            ),
        )

    def __str__(self) -> str:
        return self.sample_id


class StoredSample(TypedDict):
    stored_sample: bool


class TestRequestManager(models.Manager["TestRequest"]):
    """Test requests as laboratory staff see and handle them; they hold no patient
    field."""

    def to_analyse(self) -> models.QuerySet[WithAnnotations[TestRequest, StoredSample]]:
        """Test requests the analyser has not run yet, in the order they arrived.
        A sample arrives with its lab order; it is a stored sample once another
        test on it has been analysed."""
        analysed_on_same_sample = TestRequest.objects.filter(
            sample=OuterRef("sample"), analysed_at__isnull=False
        )
        return (
            self.filter(analysed_at__isnull=True)
            .annotate(stored_sample=Exists(analysed_on_same_sample))
            .select_related("sample")
            .order_by("arrived_at", "pk")
        )

    def analysed(self) -> models.QuerySet[TestRequest]:
        """Analysed test requests, newest first."""
        return (
            self.filter(analysed_at__isnull=False)
            .select_related("sample")
            .order_by("-analysed_at", "-pk")
        )

    def reports_to_send(self, practice: Practice) -> models.QuerySet[TestRequest]:
        """`practice`'s analysed test requests whose lab reports it has not
        acknowledged yet."""
        return (
            self.filter(
                sample__practice=practice,
                analysed_at__isnull=False,
                report_acknowledged_at__isnull=True,
            )
            .select_related("sample")
            .order_by("pk")
        )

    @transaction.atomic
    def receive(
        self,
        *,
        practice: Practice,
        sample_id: str,
        test: str | None,
        screened: bool | None,
        gender: str | None,
        age: int | None,
        sample_age_hours: int | None,
        now: datetime,
    ) -> TestRequest:
        """Receive a lab order from `practice` as a test request, recorded once
        however often it arrives. A lab order sent again with another screened,
        gender or age is refused (conflicting_order on each field that differs),
        so the practice does not believe a correction went through; the first
        values stay. The parts are as the order arrived: no patient name, no
        values, no clinical indication, no collection time; a part left out is
        None. Each is checked against the model fields. Raises ValidationError
        with one error for each part the Sample or TestRequest fields refuse
        (web/shared/parsing.py), and on `screened` when a CBC order does not say
        whether it is screened or a ferritin order does: the hospital screens
        what the practice says to, so a CBC without the yes or no would quietly
        go unscreened."""
        values = parsed(
            (Sample, {"sample_id": sample_id}),
            (
                TestRequest,
                {
                    "test": test,
                    "screened": screened,
                    "gender": gender,
                    "age": age,
                    "sample_age_hours": sample_age_hours,
                },
            ),
        )
        if Test(values["test"]).takes_indication():
            if values["screened"] is None:
                raise ValidationError(
                    {
                        "screened": ValidationError(
                            "A CBC order says whether the CBC is screened.",
                            code="screened_required",
                        )
                    }
                )
        elif values["screened"] is not None:
            raise ValidationError(
                {
                    "screened": ValidationError(
                        "A ferritin order says nothing of screening.",
                        code="screened_not_for_ferritin",
                    )
                }
            )
        sample, _ = Sample.objects.get_or_create(
            practice=practice, sample_id=values.pop("sample_id")
        )
        test_request, created = self.get_or_create(
            sample=sample,
            test=values.pop("test"),
            defaults={**values, "arrived_at": now},
        )
        # The sample's age is left out: a resend after a lost acknowledgement
        # arrives later, so its age legitimately differs.
        differing = {
            name: ValidationError(
                "This lab order differs from the one received for this sample"
                " and test; the hospital keeps the first.",
                code="conflicting_order",
            )
            for name in ("screened", "gender", "age")
            if not created and getattr(test_request, name) != values[name]
        }
        if differing:
            raise ValidationError(differing)
        return test_request

    @transaction.atomic
    def acknowledge(
        self,
        *,
        practice: Practice,
        lab_reports: list[tuple[str, str | None]],
        now: datetime,
    ) -> None:
        """Record that `practice` has these lab reports of its own, each named by
        sample ID and test, so they are handed out no more. Naming one twice
        refuses them all."""
        once_each("acknowledgements", lab_reports, code="duplicate_lab_report")
        named = models.Q(pk__in=[])
        for sample_id, test in lab_reports:
            named |= models.Q(sample__sample_id=sample_id, test=test)
        self.filter(
            named, sample__practice=practice, report_acknowledged_at__isnull=True
        ).update(report_acknowledged_at=now)


class TestRequest(models.Model):
    """One test on a sample, as its lab order asked for it; it holds no patient
    field."""

    sample = models.ForeignKey(
        Sample, on_delete=models.PROTECT, related_name="test_requests"
    )
    test = models.CharField(max_length=8, choices=Test.choices)
    # The practice's decision by its rule (ClinicalIndication.is_screened in the
    # practice), which is all the hospital learns of the clinical indication; None
    # for ferritin, which is never screened.
    screened = models.BooleanField(null=True, blank=True)
    gender = models.CharField(max_length=6, choices=Gender.choices)
    age = models.PositiveSmallIntegerField()
    # No general practitioner field: the sample's practice says who ordered.
    # How old the sample was when the lab order arrived, in whole hours: what
    # the laboratory needs to judge its values, not when it was collected.
    sample_age_hours = models.PositiveSmallIntegerField()
    # When the lab order arrived, so the laboratory knows how old the sample is
    # now. With sample_age_hours it gives the collection time to the hour; the
    # laboratory knows that much anyway, as it sees the order arrive.
    arrived_at = models.DateTimeField()
    # None until the analyser has run.
    analysed_at = models.DateTimeField(null=True, blank=True)
    results = models.JSONField(null=True, blank=True)
    # None for ferritin, which is never screened, and until analysed.
    screening_result = models.CharField(
        max_length=22, choices=ScreeningResult.choices, null=True, blank=True
    )
    # The deployed screening model that screened this CBC; None when not screened.
    screened_by = models.ForeignKey(
        DeployedScreeningModel,
        on_delete=models.PROTECT,
        related_name="screening_results",
        null=True,
        blank=True,
    )
    # None until the practice's app confirms it has the lab report.
    report_acknowledged_at = models.DateTimeField(null=True, blank=True)

    objects = TestRequestManager()

    class Meta:
        constraints = (
            models.UniqueConstraint(
                fields=["sample", "test"], name="one_test_per_sample"
            ),
            models.CheckConstraint(
                condition=models.Q(test=Test.CBC, screened__isnull=False)
                | models.Q(test=Test.FERRITIN, screened__isnull=True),
                name="screened_says_of_a_cbc_only",
                violation_error_code="screened_says_of_a_cbc_only",
                violation_error_message="Only a CBC says whether it is screened.",
            ),
        )

    def __str__(self) -> str:
        return f"{self.sample.sample_id} {self.test}"

    def sample_age_hours_at(self, now: datetime) -> int:
        """How old the sample is at `now`, in whole hours: its age when the lab
        order arrived, and the hours since."""
        return self.sample_age_hours + int(
            (now - self.arrived_at).total_seconds() // 3600
        )

    def is_eligible(self) -> bool:
        """Whether the screening covers the CBC: the practice screened it, and
        gender female and an age in the trained range, which the hospital
        checks itself. Which condition excluded a CBC is not recorded, because
        nobody acts on it."""
        return (
            bool(self.screened)
            and self.gender == Gender.FEMALE
            and ELIGIBLE_AGES[0] <= self.age <= ELIGIBLE_AGES[1]
        )

    @property
    def ferritin_suggested(self) -> bool:
        """Whether ferritin is suggested: all the lab report says about screening."""
        return self.screening_result == ScreeningResult.FERRITIN_SUGGESTED

    @transaction.atomic
    def run_analyser(self, *, directory: Path, now: datetime) -> TestRequest:
        """Record what the analyser measures for this test, screen a CBC with the
        deployed screening model in `directory`, and so release the lab report:
        it goes out with the analysis, never before."""
        # Read analysed_at again inside the transaction: this in-memory copy may
        # predate another analysis of the same test.
        self.refresh_from_db(fields=["analysed_at"])
        if self.analysed_at is not None:
            raise ValidationError(
                "This test has already been analysed.", code="already_analysed"
            )
        results = analyser.measure(self.sample.sample_id, Test(self.test))
        if results is None:
            raise ValidationError(
                "The analyser has no tube for this sample ID.", code="no_tube"
            )
        self.results = results
        self.analysed_at = now
        if self.test == Test.CBC:
            self._screen(directory)
        self.save(
            update_fields=[
                "results",
                "analysed_at",
                "screening_result",
                "screened_by",
            ]
        )
        return self

    def _screen(self, directory: Path) -> None:
        """Set an analysed CBC's screening result: not screened when the screening
        does not cover it, screening failed without a usable deployed screening
        model or when the analyser did not report every CBC value (the model
        cannot read it, and the lab report is released all the same), otherwise
        the model's decision. Nothing else about the screening is kept."""
        if not self.is_eligible():
            self.screening_result = ScreeningResult.NOT_SCREENED
            return
        deployed = Deployment.objects.screener(directory)
        if isinstance(deployed, NoUsableModel):
            self.screening_result = ScreeningResult.SCREENING_FAILED
            return
        results = self.results or {}
        if any(
            results.get(var) is None or math.isnan(results[var]) for var in CBC_VARS
        ):
            self.screening_result = ScreeningResult.SCREENING_FAILED
            return
        suggested = deployed.suggests_ferritin(results, self.age)
        self.screening_result = (
            ScreeningResult.FERRITIN_SUGGESTED
            if suggested
            else ScreeningResult.FERRITIN_NOT_SUGGESTED
        )
        self.screened_by = deployed.deployed_screening_model
