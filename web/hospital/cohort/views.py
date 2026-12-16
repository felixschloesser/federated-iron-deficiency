from typing import Any

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from ml.hospital.training_cohort import RUNS_PER_PATIENT
from ml.shared.cohort import CBC_VARS
from web.hospital.cohort.models import IRON_DEFICIENCY, LabRecord, TrainingCohort
from web.shared.accounts.mixins import LaboratoryDirectorRequiredMixin, signed_in_user


class TrainingCohortView(LaboratoryDirectorRequiredMixin, TemplateView):
    template_name = "cohort/training_cohort.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        provided = TrainingCohort.objects.provided()
        summary = LabRecord.objects.summary(
            TrainingCohort.objects.exhausted(settings.TRAINING_COHORT_DIR)
        )
        return {
            **super().get_context_data(**kwargs),
            "provided": provided,
            "summary": summary,
            "opted_out_since": None if provided is None else provided.opted_out_since(),
            "runs_per_patient": RUNS_PER_PATIENT,
            "cbc_values": len(CBC_VARS),
            "iron_deficiency": IRON_DEFICIENCY,
            "provide_url": reverse("cohort:provide"),
            "withdraw_url": reverse("cohort:withdraw"),
            "decisions": TrainingCohort.objects.select_related(
                "provided_by", "withdrawn_by"
            ),
        }


class ProvideView(LaboratoryDirectorRequiredMixin, View):
    def post(self, request: HttpRequest) -> HttpResponse:
        try:
            cohort = TrainingCohort.objects.provide(
                directory=settings.TRAINING_COHORT_DIR,
                by=signed_in_user(request),
                now=timezone.now(),
            )
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
        else:
            messages.success(
                request,
                f"Training cohort provided: {cohort.past_patients} past"
                f" patient{pluralize(cohort.past_patients)}.",
            )
        return redirect("cohort:training_cohort")


class WithdrawView(LaboratoryDirectorRequiredMixin, View):
    def post(self, request: HttpRequest) -> HttpResponse:
        try:
            TrainingCohort.objects.withdraw(
                directory=settings.TRAINING_COHORT_DIR,
                by=signed_in_user(request),
                now=timezone.now(),
            )
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
        else:
            messages.success(request, "Training cohort withdrawn.")
        return redirect("cohort:training_cohort")
