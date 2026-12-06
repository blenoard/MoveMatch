"""Behaviour checks for the offer operations: success, invalid input and conflicts.

Run from the repository root:  python -m pytest
Fixtures (fresh database, fixed date, demo logins) are in tests/conftest.py.
"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from movematch.api import create_app
from conftest import TODAY, login

DATA = Path(__file__).resolve().parents[1] / "data"
CREATE_OFFER = json.loads((DATA / "create-offer.json").read_text(encoding="utf-8"))
SAVED_OFFER = json.loads((DATA / "offer.json").read_text(encoding="utf-8"))
ERROR_EXAMPLES = json.loads((DATA / "error-examples.json").read_text(encoding="utf-8"))


def planned_error(rule: int, case: str) -> dict:
    """The planned error response for a rule, taken from data/error-examples.json."""
    return next(e for e in ERROR_EXAMPLES if e["rule"] == rule and e["case"].startswith(case))


def assert_matches_plan(response, rule: int, case: str):
    planned = planned_error(rule, case)
    assert response.status_code == planned["httpStatus"]
    assert response.json() == planned["response"]


# ----- reading moving requests ---------------------------------------------------------------------
def test_read_moving_request_has_derived_reference_and_price_range(client, lena):
    response = client.get("/moving-requests/1042", headers=lena)
    assert response.status_code == 200
    body = response.json()
    assert body["reference"] == "MM-1042"  # derived from the ID, not stored
    assert (body["priceMin"], body["priceMax"], body["volumeM3"]) == (1200, 1600, 10.5)
    assert body["status"] == "offers_received"


def test_company_sees_the_marketplace(client, keller):
    response = client.get("/moving-requests", headers=keller)
    assert response.status_code == 200
    assert [r["id"] for r in response.json()] == [1042, 1047]  # only requests that accept offers


def test_read_missing_moving_request_returns_404(client, lena):
    response = client.get("/moving-requests/9999", headers=lena)
    assert response.status_code == 404
    assert response.json() == {"code": "not_found", "message": "Requested resource not found."}


@pytest.mark.parametrize("path", ["/moving-requests/0", "/moving-requests/abc", "/offers/-1"])
def test_invalid_id_in_path_returns_422(client, keller, path):
    response = client.get(path, headers=keller)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_input"


# ----- create an offer: success ----------------------------------------------------------------------
def test_create_offer_returns_the_sample_offer(client, keller):
    """data/create-offer.json sent by Umzüge Keller (company 7) must give exactly data/offer.json."""
    created = client.post("/offers", json=CREATE_OFFER, headers=keller)
    assert created.status_code == 201
    assert created.json() == SAVED_OFFER
    assert created.headers["Location"] == "/offers/311"
    assert client.get(created.headers["Location"], headers=keller).json() == SAVED_OFFER


def test_first_offer_moves_an_open_request_to_offers_received(client, keller, marc):
    assert client.get("/moving-requests/1047", headers=marc).json()["status"] == "open"
    created = client.post("/offers", json={"movingRequestId": 1047, "price": 800}, headers=keller)
    assert created.status_code == 201
    assert created.json()["message"] is None  # the message is optional
    assert client.get("/moving-requests/1047", headers=marc).json()["status"] == "offers_received"


@pytest.mark.parametrize("price", [1200, 1600])  # both limits of the range are allowed
def test_price_at_the_limits_of_the_range_is_accepted(client, keller, price):
    created = client.post("/offers", json={"movingRequestId": 1042, "price": price}, headers=keller)
    assert created.status_code == 201


# ----- create an offer: invalid input (422) -------------------------------------------------------------
def test_price_above_the_range_is_rejected_like_planned(client, keller):
    response = client.post("/offers", json={**CREATE_OFFER, "price": 1750}, headers=keller)
    assert_matches_plan(response, 4, "Offer price outside the allowed range")
    assert client.get("/offers/311", headers=keller).status_code == 404  # nothing was saved


def test_price_below_the_range_is_rejected(client, keller):
    response = client.post("/offers", json={**CREATE_OFFER, "price": 1199}, headers=keller)
    assert response.status_code == 422
    assert response.json() == {"code": "invalid_input", "message": "price: must be between 1200 and 1600 CHF."}


@pytest.mark.parametrize("body", [
    {"movingRequestId": 1042, "price": 0},                      # price must be positive
    {"movingRequestId": 1042, "price": -5},
    {"movingRequestId": 1042, "price": 1450.5},                 # whole CHF only
    {"movingRequestId": 1042, "price": "1450"},                 # a number, not text
    {"movingRequestId": 1042},                                  # price missing
    {"price": 1450},                                            # request missing
    {"movingRequestId": 1042, "price": 1450, "companyId": 8},   # unknown field: the company comes from the login
    {"movingRequestId": 1042, "price": 1450, "message": "x" * 501},
])
def test_invalid_offer_body_returns_422_and_creates_nothing(client, keller, body):
    response = client.post("/offers", json=body, headers=keller)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_input"
    assert isinstance(response.json()["message"], str)
    assert client.get("/offers/311", headers=keller).status_code == 404


# ----- create an offer: failure cases (404, 409) ------------------------------------------------------------
def test_second_offer_of_the_same_company_is_a_conflict(client, rhein):
    # Rhein Transport (company 8) already has the pending offer 309 on request 1042 (rule 5).
    response = client.post("/offers", json={"movingRequestId": 1042, "price": 1400}, headers=rhein)
    assert_matches_plan(response, 5, "Company already has an offer")


def test_offer_on_an_assigned_request_is_a_conflict(client, zuegelprofi):
    # Request 1038 is assigned (rule 6).
    response = client.post("/offers", json={"movingRequestId": 1038, "price": 900}, headers=zuegelprofi)
    assert_matches_plan(response, 6, "Request no longer accepts offers")


def test_offer_for_a_missing_request_returns_404(client, keller):
    response = client.post("/offers", json={"movingRequestId": 9999, "price": 1000}, headers=keller)
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


# ----- read an offer --------------------------------------------------------------------------------------------
def test_read_offer(client, rhein, lena):
    for user in (rhein, lena):  # the company that made it and the customer of the request
        response = client.get("/offers/309", headers=user)
        assert response.status_code == 200
        assert response.json()["companyId"] == 8 and response.json()["status"] == "pending"


def test_read_missing_offer_returns_404(client, keller):
    assert client.get("/offers/9999", headers=keller).status_code == 404


# ----- withdraw an offer ---------------------------------------------------------------------------------------------
def test_withdraw_last_pending_offer_returns_request_to_open(client, keller, marc):
    created = client.post("/offers", json={"movingRequestId": 1047, "price": 800}, headers=keller)
    offer_url = created.headers["Location"]
    assert client.get("/moving-requests/1047", headers=marc).json()["status"] == "offers_received"
    deleted = client.delete(offer_url, headers=keller)
    assert deleted.status_code == 204 and deleted.content == b""
    assert client.get(offer_url, headers=keller).status_code == 404
    assert client.get("/moving-requests/1047", headers=marc).json()["status"] == "open"  # rule 9
    # Deleted IDs are not reused, and the company may now submit a new offer (rule 5).
    again = client.post("/offers", json={"movingRequestId": 1047, "price": 850}, headers=keller)
    assert again.status_code == 201 and again.json()["id"] == created.json()["id"] + 1


def test_withdraw_keeps_request_in_offers_received_while_other_offers_are_pending(client, rhein, lena):
    assert client.delete("/offers/309", headers=rhein).status_code == 204
    # offer 310 is still pending
    assert client.get("/moving-requests/1042", headers=lena).json()["status"] == "offers_received"


def test_withdraw_accepted_offer_is_a_conflict(client, keller):
    response = client.delete("/offers/305", headers=keller)
    assert_matches_plan(response, 9, "Withdraw an accepted offer")
    assert client.get("/offers/305", headers=keller).status_code == 200  # still there


def test_withdraw_declined_offer_is_a_conflict(client, rhein):
    response = client.delete("/offers/306", headers=rhein)
    assert response.status_code == 409
    assert response.json() == {"code": "conflict", "message": "Only a pending offer can be withdrawn."}


def test_withdraw_missing_offer_returns_404(client, keller):
    assert client.delete("/offers/9999", headers=keller).status_code == 404


# ----- persistence and error format --------------------------------------------------------------------------------------
def test_saved_offer_survives_a_restart(database_file):
    with TestClient(create_app(database_file, today=lambda: TODAY)) as first:
        created = first.post("/offers", json=CREATE_OFFER, headers=login(first, "keller"))
    with TestClient(create_app(database_file, today=lambda: TODAY)) as restarted:  # same file = a restart
        keller = login(restarted, "keller")
        assert restarted.get(created.headers["Location"], headers=keller).json() == SAVED_OFFER


def test_unknown_path_and_wrong_method_use_the_same_error_format(client, keller):
    missing = client.get("/nope")
    assert missing.status_code == 404 and missing.json()["code"] == "not_found"
    wrong = client.put("/offers/309", json=CREATE_OFFER, headers=keller)  # PUT is not part of the API
    assert wrong.status_code == 405 and wrong.json()["code"] == "method_not_allowed"


def test_start_page_leads_to_the_interface_and_the_documentation_exists(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 307 and response.headers["location"] == "/app/"
    assert client.get("/docs").status_code == 200
