"""The hospital's web app: the laboratory, its analyser stand-in, and the
screening models the laboratory director deploys."""

import os
from pathlib import Path
from typing import Any

from ml.training_cohort import budget_directory
from web.shared.accounts.roles import Role
from web.shared.settings import *

DATA_DIR: Path = data_dir("hospital")
DATABASES: dict[str, Any] = databases(DATA_DIR)
SECRET_KEY: str = secret_key(DATA_DIR)
SESSION_COOKIE_NAME, CSRF_COOKIE_NAME = cookie_names(DATA_DIR)

# This party's own apps; no other party installs them.
INSTALLED_APPS: list[str] = [
    *SHARED_APPS,
    "web.hospital.analyser",
    "web.hospital.lab",
    "web.hospital.deployment",
    "web.hospital.cohort",
]
ROLES = [Role.LABORATORY_STAFF, Role.LABORATORY_DIRECTOR]
NAVIGATION = {
    Role.LABORATORY_STAFF: [
        ("lab:test_requests", "To analyse"),
        ("lab:analysed", "Analysed"),
    ],
    Role.LABORATORY_DIRECTOR: [
        ("deployment:screening_models", "Screening models"),
        ("cohort:training_cohort", "Training cohort"),
    ],
}
ROOT_URLCONF = "web.hospital.urls"
# The web app owns it, so it creates it (in the demo, the hospital's image
# already has); writing a screening model never creates it.
SCREENING_MODELS_DIR: Path = DATA_DIR / "screening-models"
SCREENING_MODELS_DIR.mkdir(exist_ok=True)
TRAINING_COHORT_DIR: Path = DATA_DIR / "cohort"
# The hospital brings its privacy budget's ledger folder beside the training
# cohort's, as it does the screening models'; the ClientApp writes to it.
budget_directory(TRAINING_COHORT_DIR).mkdir(exist_ok=True)
# The startup's screening-models endpoint (host:port); without it, the hospital
# offers no fetching.
STARTUP_ADDRESS: str | None = os.environ.get("STARTUP_ADDRESS") or None
