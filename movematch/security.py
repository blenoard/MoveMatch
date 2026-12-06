"""Authentication and permissions (Milestone 4). No FastAPI code here: api.py connects it to the routes.

Pattern from the course walkthrough "Login and permissions":
  account -> session -> role -> permissions, checked on the server before the service is called.
- Passwords are stored only as hashes (pwdlib, Argon2) and verified with the same library.
- A login creates a session with a new random token. The browser keeps it in an HttpOnly cookie, so
  JavaScript cannot read it; API clients (Swagger UI, curl) send it as "Authorization: Bearer <token>".
- Only a hash of the token is stored, so a copy of the database does not contain usable sessions.
- Each session also has a CSRF token. Requests that change data and use the cookie must repeat it in the
  X-CSRF-Token header (see api.py). Bearer requests do not need it: a browser never attaches them by itself.
"""
import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from pwdlib import PasswordHash
from sqlalchemy.engine import Engine
from sqlmodel import Session, delete, select

from .database import Account, Company, Customer, UserSession

SESSION_LIFETIME = timedelta(hours=8)

# Roles are assigned on the server (table account); the browser never sends a role.
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "customer": frozenset({"request:write", "offer:accept"}),
    "company": frozenset({"marketplace:read", "offer:write"}),
}

password_hash = PasswordHash.recommended()
# Used when the username does not exist, so that a wrong username takes as long as a wrong password.
_DUMMY_HASH = password_hash.hash("not-a-real-password")


@dataclass(frozen=True)
class Principal:
    """The signed-in user as the service sees it."""
    account_id: int
    username: str
    role: str
    display_name: str
    customer_id: int | None
    company_id: int | None

    @property
    def permissions(self) -> frozenset[str]:
        return ROLE_PERMISSIONS.get(self.role, frozenset())

    def public(self) -> dict:
        return {"username": self.username, "role": self.role, "displayName": self.display_name,
                "customerId": self.customer_id, "companyId": self.company_id}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AccountService:
    def __init__(self, engine: Engine):
        self.engine = engine

    def _principal(self, session: Session, account: Account) -> Principal:
        if account.customer_id is not None:
            name = session.get(Customer, account.customer_id).name
        else:
            name = session.get(Company, account.company_id).name
        return Principal(account.id, account.username, account.role, name, account.customer_id, account.company_id)

    def login(self, username: str, password: str) -> tuple[str, str, Principal] | None:
        """Checks the password. Returns (session token, CSRF token, user) or None if the login is wrong."""
        with Session(self.engine) as session:
            account = session.exec(select(Account).where(Account.username == username)).first()
            valid = password_hash.verify(password, account.password_hash if account else _DUMMY_HASH)
            if not (account and valid):
                return None
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            # Expired sessions are cleaned up at every login.
            session.exec(delete(UserSession).where(UserSession.expires_at < _now()))
            session.add(UserSession(token=_digest(token), account_id=account.id, csrf_token=csrf,
                                    expires_at=_now() + SESSION_LIFETIME))
            session.commit()
            return token, csrf, self._principal(session, account)

    def resolve(self, token: str | None) -> tuple[Principal, str] | None:
        """The user and CSRF token of a valid session, or None (missing, unknown or expired)."""
        if not token:
            return None
        with Session(self.engine) as session:
            stored = session.get(UserSession, _digest(token))
            if stored is None or stored.expires_at < _now():
                return None
            return self._principal(session, session.get(Account, stored.account_id)), stored.csrf_token

    def logout(self, token: str) -> None:
        with Session(self.engine) as session:
            session.exec(delete(UserSession).where(UserSession.token == _digest(token)))
            session.commit()
