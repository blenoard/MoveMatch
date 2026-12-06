"""Shared setup for the automated checks.

Every test gets a fresh SQLite database in a temporary folder (never your own movematch.db), filled from the
small, fixed test data set tests/fixtures/seed.json, and the app runs with a fixed date, so that the results
do not depend on the day. The demo data in movematch/seed.json is larger and can change without breaking tests.

Test data: request 1038 of Marc `assigned` (offer 305 of Keller accepted, 306 of Rhein declined),
request 1042 of Lena `offers_received` (offers 309 of Rhein and 310 of Zügelprofi pending),
request 1047 of Marc `open` (no offers). The next new request gets ID 1048, the next offer 311.
"""
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from movematch import api, security
from movematch.api import create_app

# Speed: the tests hash and verify the demo passwords hundreds of times. They use Argon2 with lower cost
# settings; the application itself uses the recommended settings of pwdlib.
security.password_hash = api.password_hash = PasswordHash((Argon2Hasher(time_cost=1, memory_cost=1024),))

TODAY = date(2027, 2, 15)
TEST_SEED = Path(__file__).resolve().parent / "fixtures" / "seed.json"


def make_app(database_file, today=TODAY):
    """The application on a test database with the fixed test data and a fixed date."""
    return create_app(database_file, today=lambda: today, seed_file=TEST_SEED)

# Fictional demo accounts from movematch/seed.json: username -> password.
PASSWORDS = {"lena": "lena-demo-2026", "marc": "marc-demo-2026", "keller": "keller-demo-2026",
             "rhein": "rhein-demo-2026", "zuegelprofi": "zuegelprofi-demo-2026"}


@pytest.fixture
def database_file(tmp_path):
    return tmp_path / "movematch.db"


@pytest.fixture
def client(database_file):
    with TestClient(make_app(database_file)) as api:
        yield api


def login(client: TestClient, username: str) -> dict:
    """Signs in like the Swagger UI does and returns the Authorization header for the next requests."""
    response = client.post("/auth/token", data={"username": username, "password": PASSWORDS[username]})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def lena(client):
    return login(client, "lena")  # customer 1, owns request 1042


@pytest.fixture
def marc(client):
    return login(client, "marc")  # customer 2, owns requests 1038 and 1047


@pytest.fixture
def keller(client):
    return login(client, "keller")  # company 7, accepted offer 305


@pytest.fixture
def rhein(client):
    return login(client, "rhein")  # company 8, offers 306 and 309


@pytest.fixture
def zuegelprofi(client):
    return login(client, "zuegelprofi")  # company 9, offer 310
