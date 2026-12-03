"""Supabase sign-in and opaque, revocable application sessions."""

import re
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated
from urllib.parse import urlencode
from uuid import UUID

import httpx
from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, SecretStr

from . import account_db
from .http import Data

ACCOUNT_COOKIE = "account_session"
PKCE_COOKIE = "account_pkce"
SESSION_AGE = 7 * 24 * 60 * 60
CALLBACK = "/api/v1/auth/callback"


class AccountError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message


class Credentials(BaseModel):
    email: Annotated[str, Field(max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")]
    password: Annotated[SecretStr, Field(min_length=1, max_length=256)]


class SignedIn(BaseModel):
    signed_in: bool


def cookie_token(request: Request, name: str) -> str | None:
    value = request.cookies.get(name, "")
    return value if re.fullmatch(r"[A-Za-z0-9_-]{43}", value) else None


def session_digest(request: Request) -> bytes | None:
    token = cookie_token(request, ACCOUNT_COOKIE)
    return sha256(token.encode()).digest() if token else None


@dataclass(frozen=True)
class Auth:
    database_url: str
    url: str
    key: str
    origin: str

    @property
    def enabled(self) -> bool:
        return bool(self.database_url and self.url and self.key and self.origin)

    def check_enabled(self):
        if not self.enabled:
            raise AccountError(503, "auth_unavailable", "Account sign-in is unavailable.")

    def current_user(self, request: Request) -> UUID | None:
        cached = getattr(request.state, "workspace_user", None)
        if cached is not None:
            return cached
        if not self.enabled or ACCOUNT_COOKIE not in request.cookies:
            return None
        digest = session_digest(request)
        user = account_db.session_user(self.database_url, digest) if digest else None
        if user is None:
            raise AccountError(401, "session_expired", "Sign in again to continue.")
        request.state.workspace_user = user
        return user

    def require_user(self, request: Request) -> UUID:
        self.check_enabled()
        user = self.current_user(request)
        if user is None:
            raise AccountError(401, "sign_in_required", "Sign in to continue.")
        return user

    def set_cookie(self, response: Response, name: str, value: str, age: int, path: str = "/"):
        response.set_cookie(
            name, value, max_age=age, path=path, httponly=True,
            secure=self.origin.startswith("https://"), samesite="lax",
        )

    def sign_in(self, request: Request, response: Response, user: UUID):
        token = token_urlsafe(32)
        account_db.start_session(
            self.database_url, user, sha256(token.encode()).digest(), session_digest(request), SESSION_AGE,
        )
        self.set_cookie(response, ACCOUNT_COOKIE, token, SESSION_AGE)

    def auth_request(self, endpoint: str, payload: dict, params: dict[str, str]) -> dict:
        self.check_enabled()
        try:
            response = httpx.post(
                f"{self.url}/auth/v1/{endpoint}", headers={"apikey": self.key},
                json=payload, params=params, timeout=10,
            )
            if response.status_code == 429:
                raise AccountError(429, "auth_rate_limited", "Try again in a few minutes.")
            if response.status_code in (400, 401, 403, 422):
                raise AccountError(400, "auth_rejected", "Supabase rejected the sign-in request.")
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise TypeError("Invalid auth response")
            return result
        except (httpx.HTTPError, TypeError, ValueError) as exc:
            raise AccountError(503, "auth_unavailable", "Account sign-in is unavailable.") from exc


def confirmed_user(result: dict) -> UUID:
    user = result.get("user")
    if not isinstance(user, dict) or not user.get("email_confirmed_at") or not result.get("access_token"):
        raise AccountError(401, "email_unconfirmed", "Confirm your email before signing in.")
    try:
        return UUID(user["id"])
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise AccountError(503, "auth_unavailable", "Account sign-in is unavailable.") from exc


def challenge(verifier: str) -> dict[str, str]:
    encoded = urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return {"code_challenge": encoded, "code_challenge_method": "s256"}


def auth_router(auth: Auth) -> APIRouter:
    router = APIRouter(prefix="/api/v1/auth")
    redirect = f"{auth.origin}{CALLBACK}"

    @router.post("/signup", response_model=Data[SignedIn])
    def signup(credentials: Credentials, request: Request, response: Response):
        password = credentials.password.get_secret_value()
        if len(password) < 12:
            raise AccountError(422, "weak_password", "Use at least 12 characters.")
        if len(password.encode()) > 72:
            raise AccountError(422, "password_too_long", "Use a password of up to 72 UTF-8 bytes.")
        verifier = token_urlsafe(32)
        result = auth.auth_request(
            "signup", {"email": credentials.email, "password": password, **challenge(verifier)},
            {"redirect_to": redirect},
        )
        if result.get("access_token"):
            auth.sign_in(request, response, confirmed_user(result))
            return {"data": {"signed_in": True}}
        auth.set_cookie(response, PKCE_COOKIE, verifier, 3600, CALLBACK)
        return {"data": {"signed_in": False}}

    @router.post("/login", response_model=Data[SignedIn])
    def login(credentials: Credentials, request: Request, response: Response):
        try:
            result = auth.auth_request(
                "token", {"email": credentials.email, "password": credentials.password.get_secret_value()},
                {"grant_type": "password"},
            )
        except AccountError as exc:
            if exc.code != "auth_rejected":
                raise
            raise AccountError(401, "invalid_credentials", "Check your email, password and email confirmation.") from exc
        auth.sign_in(request, response, confirmed_user(result))
        return {"data": {"signed_in": True}}

    @router.post("/google", response_model=Data[str])
    def google(response: Response):
        auth.check_enabled()
        verifier = token_urlsafe(32)
        auth.set_cookie(response, PKCE_COOKIE, verifier, 600, CALLBACK)
        query = urlencode({"provider": "google", "redirect_to": redirect, **challenge(verifier)})
        return {"data": f"{auth.url}/auth/v1/authorize?{query}"}

    @router.get("/callback", include_in_schema=False)
    def callback(request: Request, code: Annotated[str | None, Field(max_length=512)] = None):
        response = RedirectResponse("/account?auth=failed", status_code=303)
        verifier = cookie_token(request, PKCE_COOKIE)
        if code and verifier:
            try:
                result = auth.auth_request("token", {"auth_code": code, "code_verifier": verifier}, {"grant_type": "pkce"})
                auth.sign_in(request, response, confirmed_user(result))
            except AccountError:
                pass
            else:
                response.headers["location"] = "/"
        auth.set_cookie(response, PKCE_COOKIE, "", 0, CALLBACK)
        return response

    @router.post("/logout", status_code=204)
    def logout(request: Request):
        digest = session_digest(request)
        if auth.enabled and digest:
            account_db.end_session(auth.database_url, digest)
        response = Response(status_code=204)
        auth.set_cookie(response, ACCOUNT_COOKIE, "", 0)
        auth.set_cookie(response, PKCE_COOKIE, "", 0, CALLBACK)
        return response

    return router
