"""The practice's gRPC client for each laboratory it works with: it sends lab
orders and fetches lab reports (tests/practice/test_grpc_client.py)."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

import grpc
from django.conf import settings
from django.core.exceptions import ValidationError

from web.practice.ordering.models import (
    ClinicalIndication,
    Laboratory,
    LabReport,
    Order,
    Sample,
)
from web.shared.grpc import messages_pb2, messages_pb2_grpc
from web.shared.grpc.convert import from_proto, moment, to_proto
from web.shared.grpc.identity import calling_as
from web.shared.grpc.rejection import reason_for_rejection
from web.shared.vocabulary import Gender, ResultName, Test

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 10
# Shorter timeout for sending during the order's own web request, because the
# general practitioner is waiting for the page.
IN_REQUEST_TIMEOUT_SECONDS = 2


@contextmanager
def open_laboratory(
    laboratory: Laboratory,
) -> Iterator[messages_pb2_grpc.LaboratoryStub]:
    """Open a channel to the laboratory's hospital endpoint and close it
    afterwards. The channel is plaintext because the demo leaves out mutual
    TLS."""
    with grpc.insecure_channel(laboratory.address) as channel:
        yield messages_pb2_grpc.LaboratoryStub(channel)


def _send(
    endpoint: messages_pb2_grpc.LaboratoryStub,
    order: Order,
    *,
    now: datetime,
    timeout: float,
) -> None:
    """Send one order's lab order; it carries no patient name, no values, no
    clinical indication and no collection time: the shared rule's yes/no on
    screening (ClinicalIndication.is_screened), and how old the sample is in
    whole hours."""
    lab_order = messages_pb2.LabOrder(
        sample_id=order.sample.sample_id.value,
        test=to_proto(Test(order.test), messages_pb2.Test),
        gender=to_proto(Gender(order.gender), messages_pb2.Gender),
        age=order.age,
        sample_age_hours=int((now - order.sample.collected_at).total_seconds() // 3600),
    )
    # Only a CBC has an indication; a ferritin order carries no `screened`.
    if order.indication is not None:
        lab_order.screened = ClinicalIndication(order.indication).is_screened()
    endpoint.SendLabOrder(
        messages_pb2.SendLabOrderRequest(lab_order=lab_order),
        timeout=timeout,
        metadata=calling_as(settings.PARTY_NAME),
    )


def _send_opt_outs(
    endpoint: messages_pb2_grpc.LaboratoryStub,
    laboratory: Laboratory,
    *,
    now: datetime,
    timeout: float,
) -> None:
    """Send the laboratory the opt-out of each of its samples whose patient
    opted out of training, once per sample, after the sample's lab order: the
    laboratory cannot mark a sample it does not know. A refused opt-out does
    not hold back the others; it stays unsent and is tried again."""
    pending = Sample.objects.awaiting_opt_out().filter(laboratory=laboratory)
    for sample in pending:
        try:
            endpoint.OptOutOfTraining(
                messages_pb2.OptOutOfTrainingRequest(sample_id=sample.sample_id.value),
                timeout=timeout,
                metadata=calling_as(settings.PARTY_NAME),
            )
        except grpc.RpcError as error:
            if reason_for_rejection(error) is None:
                raise
            continue
        sample.confirm_opt_out(now=now)


def _send_pending(
    endpoint: messages_pb2_grpc.LaboratoryStub,
    laboratory: Laboratory,
    *,
    now: datetime,
    timeout: float = TIMEOUT_SECONDS,
) -> int:
    pending = (
        Order.objects.not_sent()
        .filter(sample__laboratory=laboratory)
        .select_related("sample__patient", "sample__sample_id")
    )
    sent = 0
    for order in pending:
        try:
            _send(endpoint, order, now=now, timeout=timeout)
        except grpc.RpcError as error:
            # A rejection of one lab order does not hold back the others; any
            # other error belongs to the whole exchange and stops it.
            reason = reason_for_rejection(error)
            if reason is None:
                raise
            order.reject(reason=reason, now=now)
            continue
        order.confirm(now=now)
        sent += 1
    _send_opt_outs(endpoint, laboratory, now=now, timeout=timeout)
    return sent


def send_pending_lab_orders(
    laboratory: Laboratory,
    *,
    now: datetime,
    timeout: float = TIMEOUT_SECONDS,
) -> int:
    """Send the laboratory every lab order for its samples that it has not
    confirmed yet, over one channel; return how many were sent. The laboratory
    records each lab order once, so sending one again is harmless. Then send
    the opt-outs of training that follow them (Sample.objects.awaiting_opt_out)."""
    with open_laboratory(laboratory) as endpoint:
        return _send_pending(endpoint, laboratory, now=now, timeout=timeout)


def unreachable(error: grpc.RpcError) -> bool:
    """Whether a failed exchange is a network failure, which may pass if one
    waits. Any other failure means the hospital refused the message, and
    waiting will not fix it."""
    match error.code():
        case grpc.StatusCode.UNAVAILABLE | grpc.StatusCode.DEADLINE_EXCEEDED:
            return True
        case _:
            return False


def failure(
    laboratory: Laboratory, error: grpc.RpcError, *, unsent: str | None = None
) -> str:
    """What to tell the general practitioner when an exchange with the
    laboratory failed: whether waiting helps, and, if the failed exchange
    carried it, that `unsent` (the lab order, the opt-out) waits for the next
    check."""
    if not unreachable(error):
        return f"{laboratory} refused a message. Tell the administrator."
    if unsent is None:
        return f"{laboratory} could not be reached. Try again later."
    return f"{laboratory} could not be reached, so {unsent} is not sent yet."


def send_now(laboratory: Laboratory, *, unsent: str, now: datetime) -> str | None:
    """Send the laboratory its pending lab orders and opt-outs while the
    general practitioner waits for the page, with the shorter timeout; return
    what to tell her if it failed, or None. What is not sent goes with the
    next check."""
    try:
        send_pending_lab_orders(laboratory, now=now, timeout=IN_REQUEST_TIMEOUT_SECONDS)
    except grpc.RpcError as error:
        return failure(laboratory, error, unsent=unsent)
    return None


@dataclass(frozen=True)
class Fetch:
    """What fetching one laboratory's new lab reports came to: how many were
    stored, and the sample ID of each that could not be stored."""

    stored: int
    unstorable: list[str]


def check_for_lab_reports(laboratory: Laboratory, *, now: datetime) -> Fetch:
    """Send the laboratory its pending lab orders and opt-outs, then fetch its
    new lab reports and store those that belong to this practice's orders.
    Every report received is acknowledged, stored or not, so the laboratory does
    not send it again; one that cannot be stored is logged and reported to the
    caller, so the general practitioner hears that a result existed."""
    with open_laboratory(laboratory) as endpoint:
        _send_pending(endpoint, laboratory, now=now)
        metadata = calling_as(settings.PARTY_NAME)
        reports = endpoint.FetchNewLabReports(
            messages_pb2.FetchNewLabReportsRequest(),
            timeout=TIMEOUT_SECONDS,
            metadata=metadata,
        ).lab_reports
        unstorable = []
        for report in reports:
            if (error := _store(report, laboratory, now=now)) is not None:
                logger.warning(
                    "%s sent a lab report on sample %s that was not stored: %s",
                    laboratory,
                    report.sample_id,
                    ", ".join(
                        violation.code or ""
                        for violations in error.error_dict.values()
                        for violation in violations
                    ),
                )
                unstorable.append(report.sample_id)
        if reports:
            endpoint.AcknowledgeLabReports(
                messages_pb2.AcknowledgeLabReportsRequest(
                    acknowledgements=[
                        messages_pb2.Acknowledgement(
                            sample_id=report.sample_id, test=report.test
                        )
                        for report in reports
                    ]
                ),
                timeout=TIMEOUT_SECONDS,
                metadata=metadata,
            )
    return Fetch(stored=len(reports) - len(unstorable), unstorable=unstorable)


def _store(
    report: messages_pb2.LabReport, laboratory: Laboratory, *, now: datetime
) -> ValidationError | None:
    """Store a lab report (LabReport.objects.receive); return why if it is
    refused, else None. A report that cannot be stored is still acknowledged, so it is
    sent only once and does not hold back the others."""
    try:
        LabReport.objects.receive(
            laboratory=laboratory,
            sample_id=report.sample_id,
            test=from_proto(report.test, messages_pb2.Test, Test),
            results=[
                (
                    from_proto(result.name, messages_pb2.ResultName, ResultName),
                    result.value if result.HasField("value") else None,
                )
                for result in report.results
            ],
            ferritin_suggested=report.ferritin_suggested
            if report.HasField("ferritin_suggested")
            else None,
            released_at=moment(report.released_at)
            if report.HasField("released_at")
            else None,
            now=now,
        )
    except ValidationError as error:
        return error
    return None


@dataclass(frozen=True)
class Check:
    """The outcome of checking every laboratory for lab reports: how many were
    asked, how many reports were stored, and which laboratories failed."""

    asked: int
    fetched: int
    unstorable: list[tuple[Laboratory, list[str]]]
    failures: list[tuple[Laboratory, grpc.RpcError]]


def check_every_laboratory(*, now: datetime) -> Check:
    """Check each laboratory in turn; a failure at one does not stop the others."""
    asked, fetched, unstorable, failures = 0, 0, [], []
    for laboratory in Laboratory.objects.order_by("name"):
        asked += 1
        try:
            fetch = check_for_lab_reports(laboratory, now=now)
        except grpc.RpcError as error:
            failures.append((laboratory, error))
            continue
        fetched += fetch.stored
        if fetch.unstorable:
            unstorable.append((laboratory, fetch.unstorable))
    return Check(asked=asked, fetched=fetched, unstorable=unstorable, failures=failures)
