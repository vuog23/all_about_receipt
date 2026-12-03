"""FastAPI entry point and same-origin receipt workspace."""

import logging
import os
from datetime import date
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode, urlsplit
from uuid import UUID

import psycopg
from dotenv import dotenv_values
from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ai.ocr.content_filter.selection import ExtractionSettings
from ai.openai_responses import StructuredOutputUnavailable
from ai.persona.spending import PersonaSlice, SpendingProfile, generate_profile

from . import db
from .accounts import account_router
from .auth import CALLBACK, AccountError, Auth, auth_router
from .bill_shares import bill_share_router
from .http import Data, error
from .persona_db import PersonaRefreshInProgress, daily_profile
from .receipt_drafts import DraftTokens, account_owner
from .receipt_routes import receipt_router
from .receipt_upload import MAX_IMAGE_BYTES, VERCEL_UPLOAD_BYTES
from .receipt_worker import ReceiptWorker
from .spending import SpendingSummary, summarize_spending

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
PUBLIC_ROUTES = {
    ("GET", "/account"),
    ("GET", "/api/v1/account"),
    ("GET", CALLBACK),
    ("POST", "/api/v1/auth/signup"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/google"),
    ("POST", "/api/v1/auth/logout"),
}
logger = logging.getLogger(__name__)
SpendingMonth = Annotated[str | None, Query(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")]


class PersonaResult(BaseModel):
    pattern: list[PersonaSlice]
    profile: SpendingProfile | None


class PersonaSnapshot(BaseModel):
    month: str | None
    pattern: list[PersonaSlice]


class PersonaRequest(BaseModel):
    persona_token: str = Field(min_length=1, max_length=4096)


def create_app(
    *, database_url: str | None = None, jev_key: str | None = None,
    supabase_url: str | None = None, supabase_key: str | None = None, app_origin: str | None = None,
    openai_key: str | None = None, extraction_settings: ExtractionSettings | None = None,
) -> FastAPI:
    settings = dotenv_values(ROOT / ".env", interpolate=False)
    if database_url is None:
        database_url = os.environ.get("DATABASE_URL", settings.get("DATABASE_URL") or "")
    if jev_key is None:
        jev_key = os.environ.get("TYPESAFE_API_KEY", settings.get("TYPESAFE_API_KEY") or "")

    def setting(name: str, override: str | None) -> str:
        return override if override is not None else os.environ.get(name, settings.get(name) or "")

    auth = Auth(
        database_url,
        setting("SUPABASE_URL", supabase_url).rstrip("/"),
        setting("SUPABASE_PUBLISHABLE_KEY", supabase_key),
        setting("APP_ORIGIN", app_origin).rstrip("/"),
    )
    app = FastAPI(title="Receipt workspace", version="1.0.0")
    openai_key = setting("OPENAI_API_KEY", openai_key)
    if extraction_settings is None:
        extraction_settings = ExtractionSettings.from_settings({**settings, **os.environ})
    bundled_ocr = os.environ.get("RECEIPT_OCR_IN_PROCESS") == "1"
    vercel = bundled_ocr or os.environ.get("VERCEL") == "1"
    worker_url = "" if bundled_ocr else setting("RECEIPT_WORKER_URL", None)
    draft_secret = setting("RECEIPT_DRAFT_SECRET", None)
    if vercel and not bundled_ocr and not worker_url:
        raise ValueError("Set RECEIPT_WORKER_URL for deployments on Vercel.")
    if vercel and not draft_secret:
        raise ValueError("Set a shared RECEIPT_DRAFT_SECRET for deployments on Vercel.")
    receipt_worker = ReceiptWorker(worker_url, setting("RECEIPT_WORKER_TOKEN", None)) if worker_url else None
    max_upload_bytes = VERCEL_UPLOAD_BYTES if vercel else MAX_IMAGE_BYTES
    scan_html = (FRONTEND / "scan.html").read_text(encoding="utf-8").replace(
        "RECEIPT_UPLOAD_LIMIT", str(max_upload_bytes),
    )
    tokens = DraftTokens(draft_secret)
    signed_in = Depends(auth.require_user)
    public_origin = urlsplit(auth.origin)

    def receipt_owner(user: UUID = signed_in) -> bytes:
        return account_owner(user)

    @app.middleware("http")
    async def response_headers(request: Request, call_next):
        path = request.url.path
        api = path == "/api" or path.startswith("/api/")
        pages = path in ("/", "/scan", "/spending", "/account", "/notifications")
        assets = path.startswith("/assets/")
        if auth.enabled and api and request.method not in ("GET", "HEAD", "OPTIONS") and (
            request.headers.get("origin") != auth.origin
        ):
            response = error(403, "invalid_origin", "This request must come from the workspace.")
        elif assets or (request.method, path) in PUBLIC_ROUTES:
            response = await call_next(request)
        else:
            try:
                await run_in_threadpool(auth.require_user, request)
            except AccountError as exc:
                response = error(exc.status, exc.code, exc.message) if api else RedirectResponse("/account", 303)
            except psycopg.Error as exc:
                response = await database_error(request, exc)
            else:
                response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if not assets:
            response.headers["Cache-Control"] = "no-store"
        if pages:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' blob:; media-src 'self' blob:; "
                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
            )
            response.headers["Permissions-Policy"] = "camera=(self), microphone=()"
        return response

    @app.exception_handler(AccountError)
    async def account_error(request: Request, exc: AccountError):
        return error(exc.status, exc.code, exc.message)

    @app.exception_handler(psycopg.Error)
    async def database_error(request: Request, exc: psycopg.Error):
        logger.warning("Workspace database operation failed (%s)", type(exc).__name__)
        return error(503, "storage_unavailable", "Workspace storage is unavailable.")

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        if request.method == "PUT" and request.url.path.startswith("/api/v1/receipts/"):
            return error(422, "invalid_receipt_edit", "Check the receipt fields and currency code.")
        return error(422, "invalid_request", "Check the submitted fields.")

    @app.get("/", include_in_schema=False)
    def home(request: Request):
        if "receipt" in request.query_params:
            query = urlencode({"receipt": request.query_params["receipt"]})
            return RedirectResponse(f"/scan?{query}")
        return workspace_page("index.html")

    @app.get("/scan", include_in_schema=False)
    def scan_page():
        return HTMLResponse(scan_html)

    @app.get("/spending", include_in_schema=False)
    def spending_page():
        return workspace_page("spending.html")

    @app.get("/notifications", include_in_schema=False)
    def notifications_page():
        return workspace_page("notifications.html")

    @app.get("/account", include_in_schema=False)
    def account_page(request: Request):
        address = urlsplit(str(request.url))
        if auth.enabled and address.scheme == public_origin.scheme == "http" and (
            address.hostname in LOOPBACK_HOSTS
            and public_origin.hostname in LOOPBACK_HOSTS
            and address.hostname != public_origin.hostname
            and (address.port or 80) == (public_origin.port or 80)
        ):
            # The PKCE cookie and Supabase callback must use the same browser origin.
            return RedirectResponse(f"{auth.origin}/account")
        return workspace_page("account.html")

    def workspace_page(filename: str):
        return FileResponse(FRONTEND / filename)

    def spending_summary(month: str | None, owner: bytes) -> SpendingSummary:
        try:
            period = date.fromisoformat(f"{month}-01") if month else None
        except ValueError:
            raise AccountError(422, "invalid_month", "Choose a valid month in YYYY-MM format.") from None
        if not database_url:
            raise AccountError(503, "storage_unavailable", "Receipt history is unavailable.")
        try:
            rows = db.spending_receipts(database_url, owner, month)
        except psycopg.Error:
            logger.warning("Spending history database query failed")
            raise AccountError(503, "storage_unavailable", "Receipt history is unavailable.") from None
        return summarize_spending(rows, period)

    @app.get("/api/v1/spending", response_model=Data[SpendingSummary])
    def spending(month: SpendingMonth = None, owner: bytes = Depends(receipt_owner)):
        summary = spending_summary(month, owner)
        if openai_key and any(row.tag is not None for row in summary.persona):
            summary.persona_token = tokens.issue("spending-persona", owner, PersonaSnapshot(
                month=month, pattern=summary.persona,
            ))
        return {"data": summary}

    @app.post("/api/v1/spending/persona", response_model=Data[PersonaResult])
    def spending_persona(
        selection: PersonaRequest | None = None, month: SpendingMonth = None, owner: bytes = Depends(receipt_owner),
    ):
        snapshot = None
        if selection is not None:
            try:
                snapshot = tokens.read(selection.persona_token, "spending-persona", owner, PersonaSnapshot)
            except AccountError:
                pass
        pattern = snapshot.pattern if snapshot is not None and snapshot.month == month else (
            spending_summary(month, owner).persona
        )
        if not any(row.tag is not None for row in pattern):
            return {"data": PersonaResult(pattern=pattern, profile=None)}
        if not openai_key:
            return error(503, "persona_not_configured", "Spending profile generation is not configured.")
        try:
            profile = daily_profile(database_url, owner, month, lambda: generate_profile(pattern, openai_key))
        except PersonaRefreshInProgress:
            return error(503, "persona_refreshing", "Đang làm mới chân dung chi tiêu. Hãy thử lại sau giây lát.",
                         **{"Retry-After": "3"})
        except StructuredOutputUnavailable:
            return error(503, "persona_unavailable", "Could not generate a spending profile. Try again.")
        return {"data": PersonaResult(pattern=pattern, profile=profile)}

    app.include_router(auth_router(auth))
    app.include_router(account_router(auth))
    app.include_router(bill_share_router(auth, openai_key, tokens))
    app.include_router(receipt_router(
        database_url, jev_key, receipt_owner, tokens, openai_key, extraction_settings,
        worker=receipt_worker, max_upload_bytes=max_upload_bytes,
    ))
    app.mount("/assets", StaticFiles(directory=FRONTEND / "assets", check_dir=False), name="assets")
    return app


app = create_app()
