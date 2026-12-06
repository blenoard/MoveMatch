"""Security checks (Milestone 4): login, sessions, CSRF, role permissions and ownership.

For every protected operation we check that the right user is allowed and that the others are denied,
and for a denied change that the stored data stays unchanged (course: "compare the page and the saved data").
"""
import json
import sqlite3
from pathlib import Path

import pytest

from conftest import PASSWORDS, login

DATA = Path(__file__).resolve().parents[1] / "data"
CREATE_REQUEST = json.loads((DATA / "create-moving-request.json").read_text(encoding="utf-8"))
UNAUTHENTICATED = {"code": "unauthenticated", "message": "Please sign in."}


# ----- login and sessions --------------------------------------------------------------------------------
def test_browser_login_sets_an_httponly_cookie_and_returns_the_user(client):
    response = client.post("/auth/login", json={"username": "lena", "password": PASSWORDS["lena"]})
    assert response.status_code == 200
    body = response.json()
    assert body["user"] == {"username": "lena", "role": "customer", "displayName": "Lena Meier",
                            "customerId": 1, "companyId": None}
    assert len(body["csrfToken"]) >= 32
    cookie = response.headers["set-cookie"].lower()
    assert "movematch_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert client.get("/auth/me").json() == body  # the session is restored from the cookie


@pytest.mark.parametrize("username, password", [("lena", "wrong-password"), ("nobody", "lena-demo-2026"),
                                                ("LENA", PASSWORDS["lena"])])
def test_wrong_login_is_rejected_with_the_same_message(client, username, password):
    response = client.post("/auth/login", json={"username": username, "password": password})
    assert response.status_code == 401
    assert response.json() == {"code": "unauthenticated", "message": "Username or password is wrong."}
    assert "set-cookie" not in response.headers
    token = client.post("/auth/token", data={"username": username, "password": password})
    assert token.status_code == 401


def test_passwords_are_stored_only_as_hashes(client, database_file):
    with sqlite3.connect(database_file) as db:
        hashes = [row[0] for row in db.execute("SELECT password_hash FROM account")]
    assert len(hashes) == 5
    assert all(h.startswith("$argon2") for h in hashes)
    assert not any(password in h for h in hashes for password in PASSWORDS.values())


def test_session_tokens_are_stored_only_as_hashes(client, database_file):
    token = login(client, "lena")["Authorization"].removeprefix("Bearer ")
    with sqlite3.connect(database_file) as db:
        stored = [row[0] for row in db.execute("SELECT token FROM user_session")]
    assert stored and token not in stored


def test_logout_ends_the_session_on_the_server(client):
    lena = login(client, "lena")
    assert client.get("/auth/me", headers=lena).status_code == 200
    assert client.post("/auth/logout", headers=lena).status_code == 204
    assert client.get("/auth/me", headers=lena).status_code == 401  # the old token no longer works
    assert client.get("/moving-requests", headers=lena).status_code == 401


def test_expired_session_is_rejected(client, database_file):
    lena = login(client, "lena")
    with sqlite3.connect(database_file) as db:
        db.execute("UPDATE user_session SET expires_at = '2000-01-01 00:00:00.000000'")
    response = client.get("/moving-requests", headers=lena)
    assert response.status_code == 401 and response.json() == UNAUTHENTICATED


def test_made_up_token_is_rejected(client):
    response = client.get("/moving-requests", headers={"Authorization": "Bearer not-a-session"})
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


# ----- CSRF protection for the session cookie ---------------------------------------------------------------
def test_cookie_request_that_changes_data_needs_the_csrf_token(client):
    csrf = client.post("/auth/login", json={"username": "marc", "password": PASSWORDS["marc"]}).json()["csrfToken"]
    without = client.delete("/moving-requests/1047")
    assert without.status_code == 403
    assert without.json() == {"code": "csrf_failed", "message": "Missing or wrong X-CSRF-Token header."}
    wrong = client.delete("/moving-requests/1047", headers={"X-CSRF-Token": "guessed"})
    assert wrong.status_code == 403
    assert client.get("/moving-requests/1047").status_code == 200  # reading needs no token; still there
    assert client.delete("/moving-requests/1047", headers={"X-CSRF-Token": csrf}).status_code == 204


# ----- visitors (not signed in) -------------------------------------------------------------------------------
def test_visitor_can_use_the_public_operations(client):
    assert client.get("/furniture-types").status_code == 200
    assert client.post("/price-estimates", json=CREATE_REQUEST).status_code == 200
    assert client.get("/app/").status_code == 200


@pytest.mark.parametrize("method, path, body", [
    ("GET", "/moving-requests", None),
    ("GET", "/moving-requests/1042", None),
    ("POST", "/moving-requests", CREATE_REQUEST),
    ("PUT", "/moving-requests/1047", CREATE_REQUEST),
    ("DELETE", "/moving-requests/1047", None),
    ("GET", "/offers", None),
    ("GET", "/offers/309", None),
    ("POST", "/offers", {"movingRequestId": 1042, "price": 1450}),
    ("DELETE", "/offers/309", None),
    ("POST", "/offers/309/accept", None),
    ("GET", "/auth/me", None),
])
def test_visitor_is_asked_to_sign_in_for_everything_else(client, method, path, body):
    response = client.request(method, path, json=body)
    assert response.status_code == 401
    assert response.json() == UNAUTHENTICATED


# ----- role permissions: the route refuses before the service is called -----------------------------------------
def test_company_cannot_create_change_or_delete_requests(client, keller, marc):
    assert client.post("/moving-requests", json=CREATE_REQUEST, headers=keller).status_code == 403
    assert client.put("/moving-requests/1047", json=CREATE_REQUEST, headers=keller).status_code == 403
    denied = client.delete("/moving-requests/1047", headers=keller)
    assert denied.status_code == 403
    assert denied.json() == {"code": "forbidden", "message": "Your role (company) may not do this."}
    assert client.get("/moving-requests/1047", headers=marc).json()["distanceKm"] == 15  # unchanged


def test_company_cannot_accept_an_offer(client, rhein, lena):
    assert client.post("/offers/309/accept", headers=rhein).status_code == 403
    assert client.get("/offers/309", headers=lena).json()["status"] == "pending"


def test_customer_cannot_make_or_withdraw_offers(client, lena):
    denied = client.post("/offers", json={"movingRequestId": 1042, "price": 1450}, headers=lena)
    assert denied.status_code == 403
    assert denied.json() == {"code": "forbidden", "message": "Your role (customer) may not do this."}
    assert client.delete("/offers/309", headers=lena).status_code == 403
    assert len(client.get("/offers", params={"movingRequestId": 1042}, headers=lena).json()) == 2


# ----- ownership: same role, but somebody else's record ---------------------------------------------------------------
def test_customer_sees_only_her_own_requests(client, lena, marc):
    assert [r["id"] for r in client.get("/moving-requests", headers=lena).json()] == [1042]
    assert [r["id"] for r in client.get("/moving-requests", headers=marc).json()] == [1038, 1047]
    denied = client.get("/moving-requests/1047", headers=lena)
    assert denied.status_code == 403
    assert denied.json() == {"code": "forbidden", "message": "You do not have access to this moving request."}


def test_customer_cannot_change_or_delete_another_customers_request(client, lena, marc):
    changed = client.put("/moving-requests/1047", json=CREATE_REQUEST, headers=lena)
    assert changed.status_code == 403
    assert changed.json() == {"code": "forbidden", "message": "You can only manage your own moving requests."}
    assert client.delete("/moving-requests/1047", headers=lena).status_code == 403
    assert client.get("/moving-requests/1047", headers=marc).json()["priceMax"] == 900  # unchanged


def test_customer_cannot_see_or_accept_offers_on_another_customers_request(client, marc, lena):
    assert client.get("/offers", params={"movingRequestId": 1042}, headers=marc).status_code == 403
    assert client.get("/offers/309", headers=marc).status_code == 403
    denied = client.post("/offers/309/accept", headers=marc)
    assert denied.status_code == 403
    assert denied.json() == {"code": "forbidden", "message": "Only the customer of the request can accept an offer."}
    assert client.get("/moving-requests/1042", headers=lena).json()["status"] == "offers_received"  # unchanged


def test_company_cannot_withdraw_or_read_a_competitors_offer(client, keller, rhein):
    denied = client.delete("/offers/309", headers=keller)  # 309 belongs to Rhein Transport
    assert denied.status_code == 403
    assert denied.json() == {"code": "forbidden", "message": "You can only withdraw your own offers."}
    assert client.get("/offers/309", headers=keller).status_code == 403  # competitors' prices stay private
    assert client.get("/offers/309", headers=rhein).json()["status"] == "pending"  # still there


def test_company_sees_assigned_request_only_if_it_made_an_offer(client, keller, zuegelprofi):
    assert client.get("/moving-requests/1038", headers=keller).status_code == 200  # Keller's offer was accepted
    assert client.get("/moving-requests/1038", headers=zuegelprofi).status_code == 403  # no offer on it


def test_the_acting_user_comes_from_the_session_not_from_the_request(client, keller):
    # The old stand-in headers of Milestone 3 have no effect any more.
    created = client.post("/offers", json={"movingRequestId": 1047, "price": 800},
                          headers={**keller, "X-Company-Id": "8"})
    assert created.status_code == 201 and created.json()["companyId"] == 7
