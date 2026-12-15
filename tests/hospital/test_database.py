"""Two processes write one party's SQLite file: the web app, and the gRPC
endpoint or the check for lab reports. The second process is a thread holding
a transaction on its own connection, which is what the lock sees of it."""

import sqlite3
import threading
from datetime import UTC, datetime

import pytest
from django.db import connection

pytestmark = pytest.mark.django_db(transaction=True)

# Long enough for the service to reach its write while the other process holds the lock.
OTHER_COMMITS_AFTER_SECONDS = 0.3
NOW = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)


def test_a_write_waits_for_the_other_process_instead_of_failing() -> None:
    from tests.hospital.conftest import make_practice
    from web.hospital.lab.models import TestRequest
    from web.shared.vocabulary import Gender, Test

    practice = make_practice()
    other = sqlite3.connect(
        connection.settings_dict["NAME"], isolation_level=None, check_same_thread=False
    )
    # The other process is in the middle of a write: it holds the lock until it commits.
    other.execute("BEGIN")
    other.execute("UPDATE django_migrations SET app = app")
    commit = threading.Timer(OTHER_COMMITS_AFTER_SECONDS, other.execute, ["COMMIT"])
    commit.start()
    try:
        TestRequest.objects.receive(
            practice=practice,
            sample_id="135318",
            test=Test.CBC,
            screened=True,
            gender=Gender.FEMALE,
            age=30,
            sample_age_hours=1,
            now=NOW,
        )
    finally:
        commit.join()
        other.close()

    assert TestRequest.objects.count() == 1
