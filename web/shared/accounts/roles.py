"""The roles a user may have; a user without one cannot log in."""

from typing import TYPE_CHECKING, assert_never

from django.conf import settings
from django.db import models
from django.urls import reverse

# Imported only for annotations: the settings import Role before Django has loaded
# its apps, so these models cannot be imported at runtime.
if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractBaseUser, AnonymousUser


class Role(models.TextChoices):
    GENERAL_PRACTITIONER = "general_practitioner", "general practitioner"
    LABORATORY_STAFF = "laboratory_staff", "laboratory staff"
    LABORATORY_DIRECTOR = "laboratory_director", "laboratory director"
    DATA_SCIENTIST = "data_scientist", "data scientist"

    def people(self) -> str:
        """The people with this role, in the plural, as a sentence names them."""
        match self:
            case Role.GENERAL_PRACTITIONER:
                return "general practitioners"
            case Role.LABORATORY_STAFF:
                return "laboratory staff"
            case Role.LABORATORY_DIRECTOR:
                return "laboratory directors"
            case Role.DATA_SCIENTIST:
                return "data scientists"
            case _:
                assert_never(self)

    def nav_links(self) -> list[dict[str, str]]:
        """The links to this role's pages in the page header, as this party's
        settings list them (settings.NAVIGATION), so shared code names no party's
        pages."""
        return [
            {"url": reverse(url_name), "label": label}
            for url_name, label in settings.NAVIGATION[self]
        ]

    def start_url(self) -> str:
        """The page a user of this role lands on after logging in: the first of
        their header links."""
        return self.nav_links()[0]["url"]


def role_of(user: "AbstractBaseUser | AnonymousUser | None") -> Role | None:
    """Return the user's role in this party's web app.

    Returns None for an account without a role, or with a role that belongs to
    another party (one not in settings.NAVIGATION), since that role's pages are not
    served here."""
    value = getattr(user, "role", None)
    if value is None:
        return None
    role = Role(value)
    return role if role in settings.NAVIGATION else None
