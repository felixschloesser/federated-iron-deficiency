"""The hospital's roles: who logs in to its web app, and where they land."""

import pytest
from django.conf import settings
from django.test import Client
from django.urls import resolve, reverse

from web.shared.accounts.models import User
from web.shared.accounts.roles import Role, role_of

pytestmark = pytest.mark.django_db
PASSWORD = "check-pass-2026"

from tests.hospital.conftest import (
    make_laboratory_director,
    make_laboratory_staff_member,
)


def test_role_of_laboratory_staff() -> None:
    assert role_of(make_laboratory_staff_member("Lab One")) is Role.LABORATORY_STAFF


def test_role_of_a_laboratory_director() -> None:
    director = make_laboratory_director("Director One")
    assert role_of(director) is Role.LABORATORY_DIRECTOR


@pytest.mark.parametrize("role", settings.NAVIGATION)
def test_each_role_of_this_party_has_its_pages_here(role: Role) -> None:
    """The role's start page and header links are this party's own: none points
    at another party's pages, which its URLconf does not serve."""
    assert resolve(role.start_url())
    assert role.nav_links()
    for link in role.nav_links():
        assert resolve(link["url"])


FOREIGN_ROLES = [role for role in Role if role not in settings.NAVIGATION]


@pytest.mark.parametrize("role", FOREIGN_ROLES)
def test_an_account_whose_role_is_another_partys_cannot_log_in_here(
    client: Client, role: Role
) -> None:
    User.objects.create_user(username="foreign", password=PASSWORD, role=role)
    response = client.post(
        reverse("login"), {"username": "foreign", "password": PASSWORD}
    )
    assert response.status_code == 200
    errors = response.context["form"].errors.as_data()
    assert [error.code for error in errors["__all__"]] == ["no_role"]
    assert "_auth_user_id" not in client.session


@pytest.mark.parametrize("role", FOREIGN_ROLES)
def test_a_logged_in_account_of_another_partys_role_gets_403_not_a_crash(
    client: Client, role: Role
) -> None:
    """Its start page is another party's, which this URLconf cannot reverse."""
    client.force_login(User.objects.create_user(username="foreign", role=role))
    assert client.get(reverse("home")).status_code == 403
    assert client.get(reverse("lab:test_requests")).status_code == 403
