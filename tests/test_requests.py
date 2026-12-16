"""Behaviour checks for the furniture catalogue, the price estimate, creating, changing and deleting moving
requests, listing the offers of a request and accepting an offer.

The app runs with a fixed date (15 February 2027, see conftest.py), so the sample data in data/ stays valid
and the checks do not depend on the day they are run.
"""
import json
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import TODAY, login, make_app

DATA = Path(__file__).resolve().parents[1] / "data"
CREATE_REQUEST = json.loads((DATA / "create-moving-request.json").read_text(encoding="utf-8"))
SAVED_REQUEST = json.loads((DATA / "moving-request.json").read_text(encoding="utf-8"))
FURNITURE_TYPES = json.loads((DATA / "furniture-types.json").read_text(encoding="utf-8"))
ERROR_EXAMPLES = json.loads((DATA / "error-examples.json").read_text(encoding="utf-8"))


def assert_matches_plan(response, rule: int, case: str):
    planned = next(e for e in ERROR_EXAMPLES if e["rule"] == rule and e["case"].startswith(case))
    assert response.status_code == planned["httpStatus"]
    assert response.json() == planned["response"]


# ----- public: furniture catalogue and price estimate --------------------------------------------------
def test_furniture_types_equal_the_sample_catalogue_without_login(client):
    response = client.get("/furniture-types")
    assert response.status_code == 200
    assert response.json() == FURNITURE_TYPES


def test_price_estimate_without_login_saves_nothing(client, lena):
    response = client.post("/price-estimates", json=CREATE_REQUEST)
    assert response.status_code == 200
    assert response.json() == {"volumeM3": 10.5, "priceMin": 1200, "priceMax": 1600, "currency": "CHF"}
    assert [r["id"] for r in client.get("/moving-requests", headers=lena).json()] == [1042]


def test_price_estimate_checks_the_same_rules(client):
    past = client.post("/price-estimates", json={**CREATE_REQUEST, "movingDate": "2026-10-06"})
    assert_matches_plan(past, 1, "Moving date lies in the past")


# ----- create a moving request (Workflow A) ----------------------------------------------------------
def test_create_request_calculates_volume_and_price_range_like_the_sample(client, lena):
    """data/create-moving-request.json sent by Lena (customer 1) gives data/moving-request.json with a new ID."""
    created = client.post("/moving-requests", json=CREATE_REQUEST, headers=lena)
    assert created.status_code == 201
    body = created.json()
    assert body["id"] == 1048 and body["reference"] == "MM-1048"  # continues after the seed (1047)
    assert created.headers["Location"] == "/moving-requests/1048"
    assert {**body, "id": 1042, "reference": "MM-1042"} == SAVED_REQUEST  # 10.5 m3, CHF 1,200 to 1,600, open
    assert client.get("/moving-requests/1048", headers=lena).json() == body
    assert [r["id"] for r in client.get("/moving-requests", headers=lena).json()] == [1042, 1048]


def test_price_range_of_a_short_move_with_lifts(client, marc):
    # 350 + 3 * 10 + 60 * 0.3 = 398 -> 338.3 and 457.7 -> rounded inwards to 350 and 450.
    body = {**CREATE_REQUEST, "distanceKm": 10,
            "fromAddress": {"postalCode": "4051", "city": "Basel", "floor": 4, "hasLift": True},
            "items": [{"furnitureTypeId": 4, "quantity": 2}]}
    created = client.post("/moving-requests", json=body, headers=marc)
    assert created.status_code == 201
    assert (created.json()["volumeM3"], created.json()["priceMin"], created.json()["priceMax"]) == (0.3, 350, 450)
    assert created.json()["customerId"] == 2  # taken from the login, not from the body


def test_moving_date_today_is_allowed(client, lena):
    created = client.post("/moving-requests", json={**CREATE_REQUEST, "movingDate": TODAY.isoformat()}, headers=lena)
    assert created.status_code == 201


def test_moving_date_in_the_past_is_rejected_like_planned(client, lena):
    response = client.post("/moving-requests", json={**CREATE_REQUEST, "movingDate": "2026-10-06"}, headers=lena)
    assert_matches_plan(response, 1, "Moving date lies in the past")
    assert len(client.get("/moving-requests", headers=lena).json()) == 1  # nothing was saved


def test_all_quantities_zero_is_rejected_like_planned(client, lena):
    items = [{"furnitureTypeId": 1, "quantity": 0}, {"furnitureTypeId": 4, "quantity": 0}]
    response = client.post("/moving-requests", json={**CREATE_REQUEST, "items": items}, headers=lena)
    assert_matches_plan(response, 2, "No furniture item")


@pytest.mark.parametrize("change", [
    {"items": []},                                           # at least one item
    {"items": [{"furnitureTypeId": 99, "quantity": 1}]},     # unknown furniture type
    {"items": [{"furnitureTypeId": 1, "quantity": 1}, {"furnitureTypeId": 1, "quantity": 2}]},  # listed twice
    {"items": [{"furnitureTypeId": 1, "quantity": 1.5}]},    # whole numbers only
    {"distanceKm": 0},
    {"movingDate": "13.03.2027"},                            # ISO format expected
    {"fromAddress": {"postalCode": "40570", "city": "Basel", "floor": 3, "hasLift": False}},
    {"status": "assigned"},                                  # unknown field: the backend sets the status
    {"customerId": 2},                                       # unknown field: the customer comes from the login
])
def test_invalid_request_body_returns_422_and_creates_nothing(client, lena, change):
    response = client.post("/moving-requests", json={**CREATE_REQUEST, **change}, headers=lena)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_input"
    assert len(client.get("/moving-requests", headers=lena).json()) == 1


# ----- change a moving request (rule 8) ---------------------------------------------------------------
def test_change_open_request_recalculates_the_price_range(client, marc):
    # Request 1047 of Marc is open: Liestal -> Basel, 15 km, 6 m3, CHF 700 to 900.
    body = {**CREATE_REQUEST, "movingDate": "2027-03-20"}
    response = client.put("/moving-requests/1047", json=body, headers=marc)
    assert response.status_code == 200
    changed = response.json()
    assert (changed["volumeM3"], changed["priceMin"], changed["priceMax"]) == (10.5, 1200, 1600)
    assert (changed["id"], changed["customerId"], changed["status"]) == (1047, 2, "open")  # unchanged
    assert client.get("/moving-requests/1047", headers=marc).json() == changed


def test_change_request_with_offers_is_a_conflict_like_planned(client, lena):
    response = client.put("/moving-requests/1042", json=CREATE_REQUEST, headers=lena)
    assert_matches_plan(response, 8, "Edit a request that already has offers")


def test_change_request_checks_input_and_existence(client, marc):
    assert client.put("/moving-requests/9999", json=CREATE_REQUEST, headers=marc).status_code == 404
    past = client.put("/moving-requests/1047", json={**CREATE_REQUEST, "movingDate": "2026-10-06"}, headers=marc)
    assert past.status_code == 422
    assert client.get("/moving-requests/1047", headers=marc).json()["movingDate"] == "2027-03-20"  # unchanged


# ----- delete a moving request (rule 8) ----------------------------------------------------------------
def test_delete_request_removes_it_together_with_its_offers(client, lena, rhein, keller):
    assert client.delete("/moving-requests/1042", headers=lena).status_code == 204
    assert client.get("/moving-requests/1042", headers=lena).status_code == 404
    assert client.get("/offers/309", headers=rhein).status_code == 404  # deleted with the request (cascade)
    assert client.get("/offers/305", headers=keller).status_code == 200  # offers of other requests stay


def test_delete_assigned_request_is_a_conflict_like_planned(client, marc):
    response = client.delete("/moving-requests/1038", headers=marc)
    assert_matches_plan(response, 8, "Delete a request that is already assigned")
    assert client.get("/moving-requests/1038", headers=marc).status_code == 200


def test_delete_missing_request_returns_404(client, marc):
    assert client.delete("/moving-requests/9999", headers=marc).status_code == 404


def test_ids_of_deleted_requests_are_not_reused(client, lena):
    first = client.post("/moving-requests", json=CREATE_REQUEST, headers=lena).json()["id"]
    assert client.delete(f"/moving-requests/{first}", headers=lena).status_code == 204
    assert client.post("/moving-requests", json=CREATE_REQUEST, headers=lena).json()["id"] == first + 1


# ----- list the offers ------------------------------------------------------------------------------------
def test_customer_lists_the_offers_of_her_request(client, lena):
    response = client.get("/offers", params={"movingRequestId": 1042}, headers=lena)
    assert response.status_code == 200
    assert [(o["id"], o["price"], o["status"]) for o in response.json()] == [(309, 1320, "pending"),
                                                                           (310, 1580, "pending")]


def test_open_request_has_no_offers(client, marc):
    assert client.get("/offers", params={"movingRequestId": 1047}, headers=marc).json() == []


def test_company_lists_only_its_own_offers(client, rhein):
    assert [o["id"] for o in client.get("/offers", headers=rhein).json()] == [306, 309]
    # On request 1042 Rhein sees its offer 309, not the offer 310 of a competitor.
    assert [o["id"] for o in client.get("/offers", params={"movingRequestId": 1042}, headers=rhein).json()] == [309]


def test_list_offers_checks_the_request_id(client, lena):
    assert client.get("/offers", params={"movingRequestId": 0}, headers=lena).status_code == 422
    assert client.get("/offers", params={"movingRequestId": 9999}, headers=lena).status_code == 404


# ----- marketplace filters --------------------------------------------------------------------------------
@pytest.mark.parametrize("params, expected", [
    ({}, [1042, 1047]),
    ({"dateFrom": "2027-03-14"}, [1047]),
    ({"dateTo": "2027-03-13"}, [1042]),
    ({"place": "zürich"}, [1042]),          # part of a city name, either address, any case
    ({"place": "44"}, [1047]),              # start of a postal code (4410 Liestal)
    ({"place": "Bern"}, []),                # 1038 goes to Bern but is assigned: not on the marketplace
])
def test_marketplace_filters(client, keller, params, expected):
    response = client.get("/moving-requests", params=params, headers=keller)
    assert response.status_code == 200
    assert [r["id"] for r in response.json()] == expected


def test_marketplace_filter_rejects_invalid_dates(client, keller):
    assert client.get("/moving-requests", params={"dateFrom": "13.03.2027"}, headers=keller).status_code == 422


# ----- accept an offer (rule 7) ------------------------------------------------------------------------
def test_accept_offer_assigns_the_request_and_declines_the_other_offers(client, lena, marc, rhein):
    response = client.post("/offers/309/accept", headers=lena)
    assert response.status_code == 200
    assert response.json()["status"] == "accepted"
    assert client.get("/offers/310", headers=lena).json()["status"] == "declined"
    assert client.get("/moving-requests/1042", headers=lena).json()["status"] == "assigned"
    assert client.get("/offers/306", headers=rhein).json()["status"] == "declined"  # other requests untouched
    assert client.get("/moving-requests/1047", headers=marc).json()["status"] == "open"


def test_accept_second_offer_is_a_conflict_like_planned(client, lena):
    assert client.post("/offers/309/accept", headers=lena).status_code == 200
    response = client.post("/offers/310/accept", headers=lena)
    assert_matches_plan(response, 7, "Request already has an accepted offer")
    assert client.get("/offers/309", headers=lena).json()["status"] == "accepted"  # nothing changed


def test_accept_withdrawn_offer_returns_404_like_planned(client, keller, marc):
    created = client.post("/offers", json={"movingRequestId": 1047, "price": 800}, headers=keller)
    assert client.delete(created.headers["Location"], headers=keller).status_code == 204
    response = client.post(created.headers["Location"] + "/accept", headers=marc)
    assert_matches_plan(response, 7, "Accepted offer does not exist any more")


def test_accepted_request_no_longer_accepts_changes(client, lena, rhein, keller):
    assert client.post("/offers/309/accept", headers=lena).status_code == 200
    assert client.delete("/offers/309", headers=rhein).status_code == 409  # accepted offers are binding (rule 9)
    assert client.delete("/moving-requests/1042", headers=lena).status_code == 409  # rule 8
    late = client.post("/offers", json={"movingRequestId": 1042, "price": 1300}, headers=keller)
    assert late.status_code == 409  # rule 6


# ----- completed is derived from the date (rule 10) ------------------------------------------------------
def test_assigned_request_is_completed_after_its_moving_date(database_file):
    # Request 1038 of Marc is assigned and moves on 6 March 2027.
    with TestClient(make_app(database_file, date(2027, 3, 6))) as on_the_day:
        marc = login(on_the_day, "marc")
        assert on_the_day.get("/moving-requests/1038", headers=marc).json()["status"] == "assigned"
        assert on_the_day.delete("/moving-requests/1038", headers=marc).status_code == 409  # booked: binding
    with TestClient(make_app(database_file, date(2027, 3, 7))) as day_after:
        marc = login(day_after, "marc")
        assert day_after.get("/moving-requests/1038", headers=marc).json()["status"] == "completed"
        # Rule 8: a completed move can be removed from the customer's list, the company keeps its record.
        keller = login(day_after, "keller")
        assert day_after.delete("/moving-requests/1038", headers=marc).status_code == 204
        assert 1038 not in [r["id"] for r in day_after.get("/moving-requests", headers=marc).json()]
        assert 1038 not in [o["movingRequestId"] for o in day_after.get("/offers", headers=marc).json()]
        assert day_after.delete("/moving-requests/1038", headers=marc).status_code == 404  # already removed
        assert day_after.get("/moving-requests/1038", headers=keller).json()["status"] == "completed"
        assert day_after.get("/offers/305", headers=keller).json()["status"] == "accepted"


# ----- persistence and the interface ----------------------------------------------------------------------
def test_created_request_survives_a_restart(database_file):
    with TestClient(make_app(database_file)) as first:
        created = first.post("/moving-requests", json=CREATE_REQUEST, headers=login(first, "lena"))
    with TestClient(make_app(database_file)) as restarted:
        assert restarted.get(created.headers["Location"], headers=login(restarted, "lena")).json() == created.json()


def test_interface_is_served_under_app_with_security_headers(client):
    page = client.get("/app/")
    assert page.status_code == 200 and "MoveMatch" in page.text
    assert "default-src 'self'" in page.headers["Content-Security-Policy"]
    assert page.headers["X-Content-Type-Options"] == "nosniff"
    assert client.get("/app/app.js").status_code == 200
