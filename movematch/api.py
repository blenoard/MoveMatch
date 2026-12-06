"""HTTP boundary: parse input, identify the user, check the permission, call the service, map outcomes to HTTP.

Order of the checks for every protected route (course walkthrough "Login and permissions"):
  identity (session, 401) -> CSRF for cookie requests that change data (403) -> role permission (403)
  -> input checks (422) -> service: existence (404), ownership (403) and business rules (409/422).
"""
import secrets
from datetime import date
from pathlib import Path
from typing import Annotated, Callable

from fastapi import Depends, FastAPI, Path as PathParameter, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

from .database import SEED, create_database
from .models import (Error, FurnitureType, LoginInput, LoginResult, MovingRequest, MovingRequestInput, Offer,
                     OfferInput, PriceEstimate, Token)
from .security import SESSION_LIFETIME, AccountService, Principal, password_hash
from .service import MoveMatchError, MoveMatchService

# The browser interface (plain HTML, CSS and JavaScript) is served by the same application under /app.
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
COOKIE = "movematch_session"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

RecordId = Annotated[int, PathParameter(ge=1)]
ERRORS = {
    401: {"model": Error, "description": "Not signed in, or the session has expired"},
    403: {"model": Error, "description": "Signed in, but not allowed (role, ownership or CSRF check)"},
    404: {"model": Error, "description": "Resource not found"},
    409: {"model": Error, "description": "Conflict with the current state"},
    422: {"model": Error, "description": "Invalid input or a violated business rule"},
}
STATUS = {"invalid_input": 422, "not_found": 404, "conflict": 409, "forbidden": 403, "csrf_failed": 403,
          "unauthenticated": 401}
LOCATION = {"Location": {"description": "Relative URL of the created resource", "schema": {"type": "string"}}}


def errors(*codes: int) -> dict:
    return {code: ERRORS[code] for code in codes}


# Swagger UI: "Authorize" asks for username and password and sends the token as a Bearer header.
bearer = OAuth2PasswordBearer(tokenUrl="/auth/token", auto_error=False,
                              description="Sign in with a demo account (see README).")


def create_app(database_file: Path, today: Callable[[], date] = date.today, secure_cookies: bool = False,
               seed_file: Path | None = None) -> FastAPI:
    app = FastAPI(title="MoveMatch API", version="1.0.0",
                  description="Milestone 4: login with roles, access checks, relational SQLite database. "
                              "Click **Authorize** and sign in with a demo account from the README "
                              "(for example `lena` / `lena-demo-2026` or `keller` / `keller-demo-2026`).")
    # Setup: one database engine; the services receive it (dependency injection by constructor).
    # seed_file: the tests use their own small, fixed data set (tests/fixtures/seed.json).
    engine = create_database(database_file, password_hash.hash, seed_file or SEED)
    app.state.service = MoveMatchService(engine, today)
    app.state.accounts = AccountService(engine)

    def get_service(request: Request) -> MoveMatchService:
        return request.app.state.service

    Service = Annotated[MoveMatchService, Depends(get_service)]

    # ----- identity and permissions ---------------------------------------------------------------------
    def current_user(request: Request, token: Annotated[str | None, Depends(bearer)]) -> Principal:
        """Resolves the session (Bearer header or cookie) to the user. Missing or expired -> 401."""
        accounts: AccountService = request.app.state.accounts
        from_cookie = token is None
        resolved = accounts.resolve(request.cookies.get(COOKIE) if from_cookie else token)
        if resolved is None:
            raise MoveMatchError("unauthenticated", "Please sign in.")
        user, csrf = resolved
        # The browser attaches the cookie to every request, also to one started by another website.
        # A changing request must therefore prove that it comes from our page: it repeats the CSRF token.
        if from_cookie and request.method not in SAFE_METHODS:
            sent = request.headers.get("X-CSRF-Token", "")
            if not secrets.compare_digest(sent, csrf):
                raise MoveMatchError("csrf_failed", "Missing or wrong X-CSRF-Token header.")
        return user

    CurrentUser = Annotated[Principal, Depends(current_user)]

    def permission(name: str):
        """A dependency that lets the request through only if the user's role has this permission."""
        def check(user: CurrentUser) -> Principal:
            if name not in user.permissions:
                raise MoveMatchError("forbidden", f"Your role ({user.role}) may not do this.")
            return user
        return check

    CustomerWriter = Annotated[Principal, Depends(permission("request:write"))]
    OfferAcceptor = Annotated[Principal, Depends(permission("offer:accept"))]
    CompanyWriter = Annotated[Principal, Depends(permission("offer:write"))]

    # ----- error mapping: every error body is {"code": ..., "message": ...} --------------------
    @app.exception_handler(MoveMatchError)
    async def business_error(request: Request, error: MoveMatchError):
        status = STATUS[error.code]
        headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
        return JSONResponse(status_code=status, headers=headers, content={"code": error.code, "message": error.message})

    @app.exception_handler(RequestValidationError)
    async def input_error(request: Request, error: RequestValidationError):
        messages = [".".join(str(part) for part in e["loc"]) + ": " + e["msg"] for e in error.errors()]
        return JSONResponse(status_code=422, content={"code": "invalid_input", "message": "; ".join(messages)})

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(error.status_code, "http_error")
        return JSONResponse(status_code=error.status_code, headers=error.headers,
                            content={"code": code, "message": str(error.detail)})

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.url.path.startswith("/app"):
            # The interface loads only its own files; it cannot be framed by another site.
            response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
            response.headers["X-Frame-Options"] = "DENY"
        return response

    # The start page leads to the interface (visitors see the start page with the login there).
    @app.get("/", include_in_schema=False)
    def start_page():
        return RedirectResponse("/app/")

    # ----- authentication ----------------------------------------------------------------------------
    def set_session_cookie(response: Response, token: str) -> None:
        response.set_cookie(COOKIE, token, max_age=int(SESSION_LIFETIME.total_seconds()), httponly=True,
                            samesite="lax", secure=secure_cookies, path="/")

    @app.post("/auth/login", response_model=LoginResult, tags=["Authentication"], operation_id="login",
              responses=errors(401, 422))
    def login(body: LoginInput, request: Request, response: Response):
        """Browser login: sets the HttpOnly session cookie and returns the CSRF token for changing requests."""
        result = request.app.state.accounts.login(body.username, body.password)
        if result is None:
            raise MoveMatchError("unauthenticated", "Username or password is wrong.")
        token, csrf, user = result
        set_session_cookie(response, token)
        return {"user": user.public(), "csrfToken": csrf}

    @app.post("/auth/token", response_model=Token, tags=["Authentication"], operation_id="createToken",
              responses=errors(401, 422))
    def create_token(form: Annotated[OAuth2PasswordRequestForm, Depends()], request: Request):
        """For the Swagger UI and curl (OAuth2 password flow): returns the session token as a Bearer token."""
        result = request.app.state.accounts.login(form.username, form.password)
        if result is None:
            raise MoveMatchError("unauthenticated", "Username or password is wrong.")
        return {"access_token": result[0], "token_type": "bearer"}

    @app.get("/auth/me", response_model=LoginResult, tags=["Authentication"], operation_id="readCurrentUser",
             responses=errors(401))
    def read_current_user(request: Request, user: CurrentUser, token: Annotated[str | None, Depends(bearer)]):
        """The signed-in user, so that the interface can restore the session after a page reload."""
        _, csrf = request.app.state.accounts.resolve(token or request.cookies.get(COOKIE))
        return {"user": user.public(), "csrfToken": csrf}

    @app.post("/auth/logout", status_code=204, response_class=Response, tags=["Authentication"],
              operation_id="logout", responses=errors(401, 403))
    def logout(request: Request, user: CurrentUser, token: Annotated[str | None, Depends(bearer)]):
        """Ends the session on the server (the token stops working) and removes the cookie."""
        request.app.state.accounts.logout(token or request.cookies.get(COOKIE))
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax", secure=secure_cookies)
        return response

    # ----- public: furniture catalogue and price estimate ----------------------------------------------
    @app.get("/furniture-types", response_model=list[FurnitureType], tags=["Furniture types"],
             operation_id="listFurnitureTypes")
    def list_furniture_types(service: Service):
        return service.list_furniture_types()

    @app.post("/price-estimates", response_model=PriceEstimate, tags=["Moving requests"],
              operation_id="estimatePrice", responses=errors(422))
    def estimate_price(body: MovingRequestInput, service: Service):
        """Public: calculates volume and price range like publishing would, but saves nothing."""
        return service.estimate_price(body.model_dump(mode="json"))

    # ----- moving requests -------------------------------------------------------------------------------
    @app.get("/moving-requests", response_model=list[MovingRequest], tags=["Moving requests"],
             operation_id="listMovingRequests", responses=errors(401, 422))
    def list_moving_requests(
            service: Service, user: CurrentUser,
            date_from: Annotated[date | None, Query(alias="dateFrom", description="Earliest moving date")] = None,
            date_to: Annotated[date | None, Query(alias="dateTo", description="Latest moving date")] = None,
            place: Annotated[str | None, Query(max_length=50, description="Start of a postal code, or part of "
                                                                         "a city name (from or to)")] = None):
        return service.list_moving_requests(user, date_from, date_to, place)

    @app.post("/moving-requests", response_model=MovingRequest, status_code=201, tags=["Moving requests"],
              operation_id="createMovingRequest",
              responses={**errors(401, 403, 422), 201: {"headers": LOCATION}})
    def create_moving_request(body: MovingRequestInput, response: Response, service: Service, user: CustomerWriter):
        created = service.create_moving_request(user, body.model_dump(mode="json"))
        response.headers["Location"] = f"/moving-requests/{created['id']}"
        return created

    @app.get("/moving-requests/{moving_request_id}", response_model=MovingRequest, tags=["Moving requests"],
             operation_id="readMovingRequest", responses=errors(401, 403, 404, 422))
    def read_moving_request(moving_request_id: RecordId, service: Service, user: CurrentUser):
        return service.get_moving_request(user, moving_request_id)

    @app.put("/moving-requests/{moving_request_id}", response_model=MovingRequest, tags=["Moving requests"],
             operation_id="replaceMovingRequest", responses=errors(401, 403, 404, 409, 422))
    def replace_moving_request(moving_request_id: RecordId, body: MovingRequestInput, service: Service,
                               user: CustomerWriter):
        return service.replace_moving_request(user, moving_request_id, body.model_dump(mode="json"))

    @app.delete("/moving-requests/{moving_request_id}", status_code=204, response_class=Response,
                tags=["Moving requests"], operation_id="deleteMovingRequest",
                responses=errors(401, 403, 404, 409, 422))
    def delete_moving_request(moving_request_id: RecordId, service: Service, user: CustomerWriter):
        service.delete_moving_request(user, moving_request_id)
        return Response(status_code=204)

    # ----- offers --------------------------------------------------------------------------------------------
    @app.get("/offers", response_model=list[Offer], tags=["Offers"], operation_id="listOffers",
             responses=errors(401, 403, 404, 422))
    def list_offers(service: Service, user: CurrentUser,
                    moving_request_id: Annotated[int | None, Query(alias="movingRequestId", ge=1)] = None):
        return service.list_offers(user, moving_request_id)

    @app.post("/offers", response_model=Offer, status_code=201, tags=["Offers"], operation_id="createOffer",
              responses={**errors(401, 403, 404, 409, 422), 201: {"headers": LOCATION}})
    def create_offer(body: OfferInput, response: Response, service: Service, user: CompanyWriter):
        offer = service.create_offer(user, body.model_dump())
        response.headers["Location"] = f"/offers/{offer['id']}"
        return offer

    @app.get("/offers/{offer_id}", response_model=Offer, tags=["Offers"], operation_id="readOffer",
             responses=errors(401, 403, 404, 422))
    def read_offer(offer_id: RecordId, service: Service, user: CurrentUser):
        return service.get_offer(user, offer_id)

    @app.delete("/offers/{offer_id}", status_code=204, response_class=Response, tags=["Offers"],
                operation_id="withdrawOffer", responses=errors(401, 403, 404, 409, 422))
    def withdraw_offer(offer_id: RecordId, service: Service, user: CompanyWriter):
        service.delete_offer(user, offer_id)
        return Response(status_code=204)

    @app.post("/offers/{offer_id}/accept", response_model=Offer, tags=["Offers"], operation_id="acceptOffer",
              responses=errors(401, 403, 404, 409, 422))
    def accept_offer(offer_id: RecordId, service: Service, user: OfferAcceptor):
        return service.accept_offer(user, offer_id)

    # The interface is mounted last, so that it can never hide an API route.
    app.mount("/app", StaticFiles(directory=FRONTEND, html=True), name="frontend")
    return app
