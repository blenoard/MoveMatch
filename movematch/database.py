"""Persistence layer: a relational SQLite database, mapped with SQLModel (SQLAlchemy).

Milestone 4 replaces the JSON file of Milestones 2 and 3. Every table below is one class; related rows are
connected by foreign keys. The database file is created on the first start and filled from seed.json.
See "Data model" in the README for the diagram.
"""
import json
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import UniqueConstraint, event
from sqlalchemy.engine import Engine
from sqlmodel import Field, Session, SQLModel, create_engine, select

SEED = Path(__file__).resolve().parent / "seed.json"


# ----- tables ----------------------------------------------------------------------------------------
class FurnitureType(SQLModel, table=True):
    __tablename__ = "furniture_type"
    id: int = Field(primary_key=True)
    name: str = Field(unique=True)
    volume_m3: float


class Customer(SQLModel, table=True):
    id: int = Field(primary_key=True)
    name: str
    email: str = Field(unique=True)


class Company(SQLModel, table=True):
    id: int = Field(primary_key=True)
    name: str = Field(unique=True)
    contact_email: str


class CompanyRegion(SQLModel, table=True):
    """The cantons a company serves (one row per company and canton)."""
    __tablename__ = "company_region"
    company_id: int = Field(foreign_key="company.id", primary_key=True, ondelete="CASCADE")
    canton: str = Field(primary_key=True, max_length=2)


class Account(SQLModel, table=True):
    """A login. The role and the customer or company it belongs to are stored on the server, never sent by
    the browser. Only the password hash is stored."""
    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(unique=True, index=True)
    password_hash: str
    role: str  # "customer" or "company" (see security.ROLE_PERMISSIONS)
    customer_id: int | None = Field(default=None, foreign_key="customer.id")
    company_id: int | None = Field(default=None, foreign_key="company.id")


class UserSession(SQLModel, table=True):
    """A signed-in browser or API client. The token is random; the CSRF token protects cookie requests."""
    __tablename__ = "user_session"
    token: str = Field(primary_key=True)
    account_id: int = Field(foreign_key="account.id", ondelete="CASCADE")
    csrf_token: str
    expires_at: datetime


class MovingRequest(SQLModel, table=True):
    __tablename__ = "moving_request"
    # AUTOINCREMENT: the IDs of deleted requests are never reused.
    __table_args__ = {"sqlite_autoincrement": True}
    id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customer.id", index=True)
    status: str = "open"  # open, offers_received, assigned (completed is derived, see service.present)
    from_postal_code: str
    from_city: str
    from_floor: int
    from_has_lift: bool
    to_postal_code: str
    to_city: str
    to_floor: int
    to_has_lift: bool
    distance_km: int
    moving_date: date
    volume_m3: float
    price_min: int
    price_max: int
    currency: str = "CHF"
    # A completed move that the customer removed from their list; the company keeps its record (rule 8).
    hidden_by_customer: bool = False


class RequestItem(SQLModel, table=True):
    """How many pieces of one furniture type belong to a request."""
    __tablename__ = "request_item"
    moving_request_id: int = Field(foreign_key="moving_request.id", primary_key=True, ondelete="CASCADE")
    furniture_type_id: int = Field(foreign_key="furniture_type.id", primary_key=True)
    position: int  # keeps the order in which the customer listed the items
    quantity: int


class Offer(SQLModel, table=True):
    # Rule 5 is also protected by the database: one offer per company and request.
    __table_args__ = (UniqueConstraint("moving_request_id", "company_id"), {"sqlite_autoincrement": True})
    id: int | None = Field(default=None, primary_key=True)
    moving_request_id: int = Field(foreign_key="moving_request.id", index=True, ondelete="CASCADE")
    company_id: int = Field(foreign_key="company.id", index=True)
    price: int
    currency: str = "CHF"
    message: str | None = None
    status: str = "pending"  # pending, accepted, declined


# ----- setup -------------------------------------------------------------------------------------------
@event.listens_for(Engine, "connect")
def _enable_foreign_keys(connection, _record):
    """SQLite checks foreign keys (and ON DELETE CASCADE) only when this is switched on per connection."""
    if type(connection).__module__.startswith("sqlite3"):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def create_database(path: Path, hash_password, seed: Path = SEED) -> Engine:
    """Opens the database file; on the first start the tables are created and filled from the seed file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    with engine.begin() as connection:  # database files created before this column existed get it here
        columns = [row[1] for row in connection.exec_driver_sql("PRAGMA table_info(moving_request)")]
        if "hidden_by_customer" not in columns:
            connection.exec_driver_sql("ALTER TABLE moving_request ADD COLUMN hidden_by_customer BOOLEAN NOT NULL DEFAULT 0")
    with Session(engine) as session:
        if session.exec(select(FurnitureType)).first() is None:
            load_seed(session, hash_password, seed)
    return engine


def load_seed(session: Session, hash_password, seed_file: Path = SEED) -> None:
    seed = json.loads(Path(seed_file).read_text(encoding="utf-8"))
    for f in seed["furniture_types"]:
        session.add(FurnitureType(id=f["id"], name=f["name"], volume_m3=f["volumeM3"]))
    for c in seed["customers"]:
        session.add(Customer(id=c["id"], name=c["name"], email=c["email"]))
    for c in seed["companies"]:
        session.add(Company(id=c["id"], name=c["name"], contact_email=c["contactEmail"]))
        session.add_all(CompanyRegion(company_id=c["id"], canton=canton) for canton in c["regions"])
    session.flush()
    for a in seed["accounts"]:
        session.add(Account(username=a["username"], password_hash=hash_password(a["password"]), role=a["role"],
                            customer_id=a.get("customerId"), company_id=a.get("companyId")))
    for r in seed["moving_requests"]:
        session.add(MovingRequest(
            id=r["id"], customer_id=r["customerId"], status=r["status"],
            from_postal_code=r["fromAddress"]["postalCode"], from_city=r["fromAddress"]["city"],
            from_floor=r["fromAddress"]["floor"], from_has_lift=r["fromAddress"]["hasLift"],
            to_postal_code=r["toAddress"]["postalCode"], to_city=r["toAddress"]["city"],
            to_floor=r["toAddress"]["floor"], to_has_lift=r["toAddress"]["hasLift"],
            distance_km=r["distanceKm"], moving_date=date.fromisoformat(r["movingDate"]),
            volume_m3=r["volumeM3"], price_min=r["priceMin"], price_max=r["priceMax"], currency=r["currency"]))
        session.flush()
        session.add_all(RequestItem(moving_request_id=r["id"], furniture_type_id=i["furnitureTypeId"],
                                    position=n, quantity=i["quantity"]) for n, i in enumerate(r["items"]))
    for o in seed["offers"]:
        session.add(Offer(id=o["id"], moving_request_id=o["movingRequestId"], company_id=o["companyId"],
                          price=o["price"], currency=o["currency"], message=o.get("message"), status=o["status"]))
    session.commit()  # SQLite continues the IDs after the highest seed ID: the next request is 1048, the next offer 311
