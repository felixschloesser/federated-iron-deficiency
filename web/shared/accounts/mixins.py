from typing import Any, ClassVar

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponseBase
from django.shortcuts import redirect

from web.shared.accounts.models import User
from web.shared.accounts.roles import Role, role_of


class RoleRequiredMixin(LoginRequiredMixin):
    """Let in only users with `role`; send anyone else to their own start page with
    a message saying why."""

    role: ClassVar[Role]

    def dispatch(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponseBase:
        user = request.user
        if not user.is_authenticated:
            return self.handle_no_permission()
        role = role_of(user)
        # Logging in requires a role here, so this happens only if the role was
        # removed after the user logged in.
        if role is None:
            raise PermissionDenied
        if role is not self.role:
            messages.error(request, f"That page is for {self.role.people()}.")
            return redirect(role.start_url())
        return super().dispatch(request, *args, **kwargs)


class GeneralPractitionerRequiredMixin(RoleRequiredMixin):
    role = Role.GENERAL_PRACTITIONER


class LaboratoryStaffRequiredMixin(RoleRequiredMixin):
    role = Role.LABORATORY_STAFF


class LaboratoryDirectorRequiredMixin(RoleRequiredMixin):
    role = Role.LABORATORY_DIRECTOR


class DataScientistRequiredMixin(RoleRequiredMixin):
    role = Role.DATA_SCIENTIST


def signed_in_user(request: HttpRequest) -> User:
    """The logged-in user, typed as a User, for a view whose role mixin has already
    let them in; the type check lets the view pass the user on to a model method."""
    if not isinstance(request.user, User):
        raise PermissionDenied
    return request.user
