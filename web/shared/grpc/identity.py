"""Identify the calling party. The client puts its name's slug in each call's
metadata, and the server trusts it.

A slug is ASCII whatever the name, which metadata requires and which a
certificate name would be too. With mutual TLS, which the demo leaves out, the
server would read the name from the client's certificate
(context.auth_context()) and only `caller` would change."""

from typing import TYPE_CHECKING

import grpc
from django.utils.text import slugify

if TYPE_CHECKING:
    from web.shared.registry import RegisteredCaller

KEY = "party"

type Metadata = tuple[tuple[str, str], ...]


def calling_as(name: str) -> Metadata:
    """The metadata that names the calling party."""
    return ((KEY, slugify(name)),)


def caller(context: grpc.ServicerContext) -> str | None:
    """The slug the call named its party by, or None if it named none."""
    named = dict(context.invocation_metadata()).get(KEY)
    return named if isinstance(named, str) and named else None


def registered_caller[Caller: RegisteredCaller](
    context: grpc.ServicerContext, model: type[Caller], noun: str
) -> Caller:
    """The calling `model` row, found by the slug the call names. A call that
    names no `noun`, or one this party does not know, is aborted before anything
    is read or recorded."""
    slug = caller(context)
    if slug is None:
        context.abort(grpc.StatusCode.UNAUTHENTICATED, f"{noun}_required")
    found = model._default_manager.filter(slug=slug).first()
    if found is None:
        context.abort(grpc.StatusCode.PERMISSION_DENIED, f"unknown_{noun}")
    return found
