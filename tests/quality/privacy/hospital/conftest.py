"""The hospital's privacy tests run in its Django app (--ds=web.hospital.settings),
with its builders."""

from tests.django_settings import use_test_settings

__all__ = ["use_test_settings"]
