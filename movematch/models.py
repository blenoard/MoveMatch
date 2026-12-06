"""API data shapes (what the API accepts and returns). Existence and rule checks belong in service.py."""
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

PositiveInt = Annotated[int, Field(strict=True, ge=1)]


class InputModel(BaseModel):
    """Base for everything a client sends: unknown fields are rejected."""
    model_config = ConfigDict(extra="forbid")


class Address(BaseModel):
    postalCode: str = Field(pattern=r"^[0-9]{4}$")
    city: str = Field(min_length=1)
    floor: int = Field(strict=True, ge=0)
    hasLift: bool = Field(strict=True)


class RequestItem(BaseModel):
    furnitureTypeId: PositiveInt
    quantity: int = Field(strict=True, ge=0)


class FurnitureType(BaseModel):
    id: PositiveInt
    name: str
    volumeM3: float


class MovingRequestInput(InputModel):
    """What the customer sends. Volume, price range, status and customer are set by the backend."""
    fromAddress: Address
    toAddress: Address
    distanceKm: PositiveInt
    movingDate: date
    items: list[RequestItem] = Field(min_length=1)


class MovingRequest(BaseModel):
    id: PositiveInt
    reference: str  # "MM-" + id, derived by the service and not stored
    customerId: PositiveInt
    status: Literal["open", "offers_received", "assigned", "completed"]
    fromAddress: Address
    toAddress: Address
    distanceKm: PositiveInt
    movingDate: date
    items: list[RequestItem]
    volumeM3: float
    priceMin: PositiveInt
    priceMax: PositiveInt
    currency: Literal["CHF"]


class PriceEstimate(BaseModel):
    """The price range for a move, calculated without saving anything (review step of Workflow A)."""
    volumeM3: float
    priceMin: PositiveInt
    priceMax: PositiveInt
    currency: Literal["CHF"]


class OfferInput(InputModel):
    movingRequestId: PositiveInt
    price: PositiveInt  # whole CHF
    message: str | None = Field(default=None, max_length=500)


class Offer(BaseModel):
    id: PositiveInt
    movingRequestId: PositiveInt
    companyId: PositiveInt
    price: PositiveInt
    currency: Literal["CHF"]
    message: str | None = None
    status: Literal["pending", "accepted", "declined"]


class LoginInput(InputModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class User(BaseModel):
    """The signed-in user. The role is assigned on the server and never sent by the browser."""
    username: str
    role: Literal["customer", "company"]
    displayName: str
    customerId: PositiveInt | None
    companyId: PositiveInt | None


class LoginResult(BaseModel):
    user: User
    csrfToken: str  # must be sent as X-CSRF-Token with every changing request that uses the session cookie


class Token(BaseModel):
    """OAuth2 password flow for the Swagger UI and curl: send it as "Authorization: Bearer <access_token>"."""
    access_token: str
    token_type: Literal["bearer"]


class Error(BaseModel):
    code: str
    message: str
