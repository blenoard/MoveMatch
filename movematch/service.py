"""Application logic: the business rules and the ownership checks. No HTTP or FastAPI code here.

Rule numbers refer to "Business rules and possible operations" in the README. Since Milestone 4 the data
lives in a relational SQLite database (database.py) and every operation knows the signed-in user (`actor`).
The route checks the role's permission first (api.py); this module checks that the record belongs to the
actor ("only my own request", "only my own offer").
"""
from datetime import date
from threading import RLock
from typing import Callable

from sqlalchemy import func, or_
from sqlalchemy.engine import Engine
from sqlmodel import Session, delete, select

from .database import FurnitureType, MovingRequest, Offer, RequestItem
from .security import Principal

# Rule 6: offers are only possible while the request is in one of these states.
ACCEPTS_OFFERS = ("open", "offers_received")

# Rule 3: rates of the draft price formula (whole CHF) and the margin of the price range.
BASE_PRICE = 350
PRICE_PER_KM = 3
PRICE_PER_M3 = 60
PRICE_PER_FLOOR_WITHOUT_LIFT = 50
MARGIN_PERCENT = 15
ROUND_TO = 50


class MoveMatchError(Exception):
    """A business, lookup or access error. `code` is mapped to an HTTP status in api.py."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code  # "invalid_input" (422), "not_found" (404), "conflict" (409) or "forbidden" (403)
        self.message = message


NOT_FOUND = "Requested resource not found."


class MoveMatchService:
    def __init__(self, engine: Engine, today: Callable[[], date] = date.today):
        self.engine = engine
        self.today = today  # injected so that tests can use a fixed date
        self.lock = RLock()  # one changing operation at a time (SQLite allows one writer)

    # ----- mapping between rows and the API shape ------------------------------------------------------
    def present(self, session: Session, request: MovingRequest) -> dict:
        """The request as the API returns it: stored fields plus the derived ones."""
        items = session.exec(select(RequestItem).where(RequestItem.moving_request_id == request.id)
                             .order_by(RequestItem.position)).all()
        status = request.status
        # Rule 10: an assigned request counts as completed once its moving date has passed.
        # The status is derived when the request is read; nobody sets it manually.
        if status == "assigned" and request.moving_date < self.today():
            status = "completed"
        return {
            "id": request.id,
            # The reference "MM-1042" is only a display format of the ID; it is not stored (see README).
            "reference": f"MM-{request.id}",
            "customerId": request.customer_id,
            "status": status,
            "fromAddress": {"postalCode": request.from_postal_code, "city": request.from_city,
                            "floor": request.from_floor, "hasLift": request.from_has_lift},
            "toAddress": {"postalCode": request.to_postal_code, "city": request.to_city,
                          "floor": request.to_floor, "hasLift": request.to_has_lift},
            "distanceKm": request.distance_km,
            "movingDate": request.moving_date.isoformat(),
            "items": [{"furnitureTypeId": i.furniture_type_id, "quantity": i.quantity} for i in items],
            "volumeM3": request.volume_m3,
            "priceMin": request.price_min,
            "priceMax": request.price_max,
            "currency": request.currency,
        }

    @staticmethod
    def present_offer(offer: Offer) -> dict:
        return {"id": offer.id, "movingRequestId": offer.moving_request_id, "companyId": offer.company_id,
                "price": offer.price, "currency": offer.currency, "message": offer.message, "status": offer.status}

    @staticmethod
    def apply_fields(request: MovingRequest, fields: dict, calculated: dict) -> None:
        source, target = fields["fromAddress"], fields["toAddress"]
        request.from_postal_code, request.from_city = source["postalCode"], source["city"]
        request.from_floor, request.from_has_lift = source["floor"], source["hasLift"]
        request.to_postal_code, request.to_city = target["postalCode"], target["city"]
        request.to_floor, request.to_has_lift = target["floor"], target["hasLift"]
        request.distance_km = fields["distanceKm"]
        request.moving_date = date.fromisoformat(fields["movingDate"])
        request.volume_m3 = calculated["volumeM3"]
        request.price_min, request.price_max = calculated["priceMin"], calculated["priceMax"]
        request.currency = calculated["currency"]

    @staticmethod
    def replace_items(session: Session, request_id: int, items: list[dict]) -> None:
        session.exec(delete(RequestItem).where(RequestItem.moving_request_id == request_id))
        session.add_all(RequestItem(moving_request_id=request_id, furniture_type_id=item["furnitureTypeId"],
                                    position=position, quantity=item["quantity"])
                        for position, item in enumerate(items))

    @staticmethod
    def find(session: Session, model, record_id: int):
        row = session.get(model, record_id)
        if row is None:
            raise MoveMatchError("not_found", NOT_FOUND)
        return row

    # ----- access rules ------------------------------------------------------------------------------------
    @staticmethod
    def has_offer_on(session: Session, company_id: int, request_id: int) -> bool:
        return session.exec(select(Offer.id).where(Offer.moving_request_id == request_id,
                                                   Offer.company_id == company_id)).first() is not None

    def can_see_request(self, session: Session, actor: Principal, request: MovingRequest) -> bool:
        """A customer sees only their own requests. A company sees the requests of the marketplace and the
        requests it has made an offer on (also after the assignment)."""
        if actor.customer_id is not None:
            return request.customer_id == actor.customer_id and not request.hidden_by_customer
        return request.status in ACCEPTS_OFFERS or self.has_offer_on(session, actor.company_id, request.id)

    def own_request(self, session: Session, actor: Principal, request_id: int) -> MovingRequest:
        request = self.find(session, MovingRequest, request_id)  # 404
        if request.customer_id != actor.customer_id:
            raise MoveMatchError("forbidden", "You can only manage your own moving requests.")
        if request.hidden_by_customer:
            raise MoveMatchError("not_found", NOT_FOUND)
        return request

    def can_see_offer(self, session: Session, actor: Principal, offer: Offer) -> bool:
        """A company sees only its own offers; a customer sees the offers on their own requests."""
        if actor.company_id is not None:
            return offer.company_id == actor.company_id
        return self.can_see_request(session, actor, session.get(MovingRequest, offer.moving_request_id))

    # ----- rules 1 to 3 -------------------------------------------------------------------------------------
    @staticmethod
    def price_range(estimate: int) -> tuple[int, int]:
        """Rule 3: estimate +/- 15 %, rounded inwards to CHF 50 (whole-number arithmetic)."""
        step = 100 * ROUND_TO
        lowest = -(-estimate * (100 - MARGIN_PERCENT) // step) * ROUND_TO  # rounded up
        highest = estimate * (100 + MARGIN_PERCENT) // step * ROUND_TO  # rounded down
        return lowest, highest

    def calculated_fields(self, session: Session, fields: dict) -> dict:
        """Checks rules 1 and 2 and returns the fields the backend calculates (rule 3)."""
        # Rule 1: the moving date must not lie in the past (today is allowed).
        if date.fromisoformat(fields["movingDate"]) < self.today():
            raise MoveMatchError("invalid_input", "movingDate: must not lie in the past.")
        volumes = {f.id: f.volume_m3 for f in session.exec(select(FurnitureType)).all()}
        type_ids = [item["furnitureTypeId"] for item in fields["items"]]
        if any(type_id not in volumes for type_id in type_ids):
            raise MoveMatchError("invalid_input", "items: unknown furniture type.")
        if len(type_ids) != len(set(type_ids)):
            raise MoveMatchError("invalid_input", "items: each furniture type may appear only once.")
        # Rule 2: at least one item with a quantity of 1 or more.
        if not any(item["quantity"] >= 1 for item in fields["items"]):
            raise MoveMatchError(
                "invalid_input", "items: at least one item with a quantity of 1 or more is required.")
        volume = round(sum(volumes[item["furnitureTypeId"]] * item["quantity"] for item in fields["items"]), 2)
        floors = sum(address["floor"] for address in (fields["fromAddress"], fields["toAddress"])
                     if not address["hasLift"])
        estimate = round(BASE_PRICE + PRICE_PER_KM * fields["distanceKm"] + PRICE_PER_M3 * volume
                         + PRICE_PER_FLOOR_WITHOUT_LIFT * floors)
        price_min, price_max = self.price_range(estimate)
        return {"volumeM3": volume, "priceMin": price_min, "priceMax": price_max, "currency": "CHF"}

    # ----- public operations (no login) ------------------------------------------------------------------------
    def list_furniture_types(self) -> list[dict]:
        with Session(self.engine) as session:
            return [{"id": f.id, "name": f.name, "volumeM3": f.volume_m3}
                    for f in session.exec(select(FurnitureType).order_by(FurnitureType.id)).all()]

    def estimate_price(self, fields: dict) -> dict:
        """The review step of Workflow A: the same checks and calculation as publishing, but nothing is saved."""
        with Session(self.engine) as session:
            return self.calculated_fields(session, fields)

    # ----- moving requests ----------------------------------------------------------------------------------------
    def list_moving_requests(self, actor: Principal, date_from: date | None = None, date_to: date | None = None,
                             place: str | None = None) -> list[dict]:
        """Customer: their own requests. Company: the marketplace (requests that accept offers), filtered by
        moving date and by the postal code or city of either address."""
        with Session(self.engine) as session:
            # Sorted by moving date, so the next move comes first.
            query = select(MovingRequest).order_by(MovingRequest.moving_date, MovingRequest.id)
            if actor.customer_id is not None:
                query = query.where(MovingRequest.customer_id == actor.customer_id,
                                    MovingRequest.hidden_by_customer.is_(False))
            else:
                query = query.where(MovingRequest.status.in_(ACCEPTS_OFFERS))
            if date_from:
                query = query.where(MovingRequest.moving_date >= date_from)
            if date_to:
                query = query.where(MovingRequest.moving_date <= date_to)
            if place and place.strip():
                text = place.strip().lower()
                query = query.where(or_(
                    MovingRequest.from_postal_code.startswith(text), MovingRequest.to_postal_code.startswith(text),
                    func.lower(MovingRequest.from_city).contains(text),
                    func.lower(MovingRequest.to_city).contains(text)))
            return [self.present(session, r) for r in session.exec(query).all()]

    def get_moving_request(self, actor: Principal, request_id: int) -> dict:
        with Session(self.engine) as session:
            request = self.find(session, MovingRequest, request_id)  # 404
            if not self.can_see_request(session, actor, request):
                raise MoveMatchError("forbidden", "You do not have access to this moving request.")
            return self.present(session, request)

    def create_moving_request(self, actor: Principal, fields: dict) -> dict:
        """Workflow A, steps 2 to 4. Checks rules 1 and 2; then calculates rule 3. The customer is the actor."""
        with self.lock, Session(self.engine) as session:
            calculated = self.calculated_fields(session, fields)
            request = MovingRequest(customer_id=actor.customer_id, status="open", from_postal_code="",
                                    from_city="", from_floor=0, from_has_lift=False, to_postal_code="", to_city="",
                                    to_floor=0, to_has_lift=False, distance_km=1, moving_date=self.today(),
                                    volume_m3=0, price_min=0, price_max=0)
            self.apply_fields(request, fields, calculated)
            session.add(request)
            session.flush()  # the database assigns the next ID (IDs of deleted requests are never reused)
            self.replace_items(session, request.id, fields["items"])
            session.commit()
            return self.present(session, request)

    def replace_moving_request(self, actor: Principal, request_id: int, fields: dict) -> dict:
        """Rule 8: a request can only be edited while it is `open`. The price range is recalculated."""
        with self.lock, Session(self.engine) as session:
            request = self.own_request(session, actor, request_id)  # 404, 403
            if request.status != "open":
                raise MoveMatchError("conflict", "A request can only be edited while it is open.")
            self.apply_fields(request, fields, self.calculated_fields(session, fields))
            self.replace_items(session, request.id, fields["items"])
            session.add(request)
            session.commit()
            return self.present(session, request)

    def delete_moving_request(self, actor: Principal, request_id: int) -> None:
        """Rule 8: before the booking the request is really deleted together with its items and offers. A booked
        move is binding and cannot be deleted. A completed move only disappears from the customer's list,
        because the company keeps its record of the job."""
        with self.lock, Session(self.engine) as session:
            request = self.own_request(session, actor, request_id)  # 404, 403
            if request.status in ACCEPTS_OFFERS:
                session.delete(request)  # items and offers follow by ON DELETE CASCADE
            elif request.moving_date < self.today():  # completed (rule 10)
                request.hidden_by_customer = True
                session.add(request)
            else:
                raise MoveMatchError("conflict", "An assigned request cannot be deleted.")
            session.commit()

    # ----- offers ---------------------------------------------------------------------------------------------------
    def list_offers(self, actor: Principal, request_id: int | None = None) -> list[dict]:
        """Customer: the offers on their own requests (to compare them). Company: only its own offers."""
        with Session(self.engine) as session:
            query = select(Offer).order_by(Offer.id)
            if request_id is not None:
                request = self.find(session, MovingRequest, request_id)  # 404
                if not self.can_see_request(session, actor, request):
                    raise MoveMatchError("forbidden", "You do not have access to this moving request.")
                query = query.where(Offer.moving_request_id == request_id)
            if actor.company_id is not None:
                query = query.where(Offer.company_id == actor.company_id)
            else:
                query = query.join(MovingRequest).where(MovingRequest.customer_id == actor.customer_id,
                                                         MovingRequest.hidden_by_customer.is_(False))
            return [self.present_offer(o) for o in session.exec(query).all()]

    def get_offer(self, actor: Principal, offer_id: int) -> dict:
        with Session(self.engine) as session:
            offer = self.find(session, Offer, offer_id)  # 404
            if not self.can_see_offer(session, actor, offer):
                raise MoveMatchError("forbidden", "You do not have access to this offer.")
            return self.present_offer(offer)

    def create_offer(self, actor: Principal, fields: dict) -> dict:
        """Workflow B, step 4. Checks in this order: request exists, rules 6, 5 and 4. The company is the actor."""
        with self.lock, Session(self.engine) as session:
            request = self.find(session, MovingRequest, fields["movingRequestId"])  # 404
            # Rule 6: the request must still accept offers.
            if request.status not in ACCEPTS_OFFERS:
                raise MoveMatchError("conflict", "Offers are only possible while the request is open or has offers.")
            # Rule 5: one offer per company and request (also a unique constraint in the database).
            if self.has_offer_on(session, actor.company_id, request.id):
                raise MoveMatchError("conflict", "This company already has an offer on this request.")
            # Rule 4: the price must lie within the range of the request (both limits included).
            if not request.price_min <= fields["price"] <= request.price_max:
                raise MoveMatchError(
                    "invalid_input", f"price: must be between {request.price_min} and {request.price_max} CHF.")
            offer = Offer(moving_request_id=request.id, company_id=actor.company_id, price=fields["price"],
                          currency="CHF", message=fields.get("message"), status="pending")
            session.add(offer)
            if request.status == "open":  # Workflow B, step 5
                request.status = "offers_received"
                session.add(request)
            session.commit()
            return self.present_offer(offer)

    def accept_offer(self, actor: Principal, offer_id: int) -> dict:
        """Workflow A, step 5 (rule 7). One transaction: offer accepted, the others declined, request assigned."""
        with self.lock, Session(self.engine) as session:
            offer = self.find(session, Offer, offer_id)  # 404, for example withdrawn in the meantime
            request = session.get(MovingRequest, offer.moving_request_id)
            if request.customer_id != actor.customer_id:
                raise MoveMatchError("forbidden", "Only the customer of the request can accept an offer.")
            if request.status not in ACCEPTS_OFFERS:
                raise MoveMatchError("conflict", "This request already has an accepted offer.")
            if offer.status != "pending":
                raise MoveMatchError("conflict", "Only a pending offer can be accepted.")
            for other in session.exec(select(Offer).where(Offer.moving_request_id == request.id)).all():
                other.status = "declined"
                session.add(other)
            offer.status = "accepted"
            request.status = "assigned"
            session.add_all([offer, request])
            session.commit()  # all or nothing
            return self.present_offer(offer)

    def delete_offer(self, actor: Principal, offer_id: int) -> None:
        """Workflow B, step 6 (withdraw an offer). Rule 9: only a pending offer can be withdrawn."""
        with self.lock, Session(self.engine) as session:
            offer = self.find(session, Offer, offer_id)  # 404
            if offer.company_id != actor.company_id:
                raise MoveMatchError("forbidden", "You can only withdraw your own offers.")
            if offer.status == "accepted":
                raise MoveMatchError("conflict", "An accepted offer is binding and cannot be withdrawn.")
            if offer.status != "pending":
                raise MoveMatchError("conflict", "Only a pending offer can be withdrawn.")
            request = session.get(MovingRequest, offer.moving_request_id)
            session.delete(offer)
            session.flush()
            still_pending = session.exec(select(Offer.id).where(Offer.moving_request_id == request.id,
                                                                Offer.status == "pending")).first()
            # Rule 9: if it was the last pending offer, the request returns to `open`.
            if request.status == "offers_received" and still_pending is None:
                request.status = "open"
                session.add(request)
            session.commit()
