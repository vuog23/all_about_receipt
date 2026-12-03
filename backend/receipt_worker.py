"""Run native OCR and receipt enrichment outside the web function."""

import asyncio
import hmac
import os
from dataclasses import dataclass
from pathlib import Path

import httpx
from dotenv import dotenv_values
from fastapi import FastAPI, Request
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool

from ai.ocr.content_filter.selection import ExtractionSettings
from ai.ocr.receipt_scanner import OCRRuntimeError, warm_ocr

from .http import error
from .receipt_upload import UPLOAD_TYPES, UploadTooLarge, image_mime, read_image
from .receipts import ReceiptRejected, ReceiptScan, analyze_receipt

http_client = httpx.Client(timeout=httpx.Timeout(180, connect=5), trust_env=False)


class WorkerBusy(Exception):
    pass


class WorkerResult(BaseModel):
    receipt: ReceiptScan
    evidence_selected: bool


@dataclass(frozen=True)
class ReceiptWorker:
    url: str
    token: str

    def __post_init__(self) -> None:
        address = httpx.URL(self.url)
        local = address.scheme == "http" and address.host in ("localhost", "127.0.0.1", "::1")
        if (
            not address.host or not (address.scheme == "https" or local) or address.userinfo
            or address.query or address.fragment or not self.token
        ):
            raise ValueError("Set RECEIPT_WORKER_URL to an HTTPS URL and configure RECEIPT_WORKER_TOKEN.")

    def analyze(self, image: bytes, mime: str, *, share: bool) -> ReceiptScan:
        try:
            response = http_client.post(
                self.url.rstrip("/") + "/analyze", content=image, params={"share": str(share).lower()},
                headers={"Content-Type": mime, "Authorization": f"Bearer {self.token}"},
            )
            if response.status_code in (422, 503):
                failure = response.json()["error"]
                if response.status_code == 422:
                    raise ReceiptRejected(failure["code"], failure["message"])
                if failure["code"] == "scan_busy":
                    raise WorkerBusy
            response.raise_for_status()
            result = WorkerResult.model_validate_json(response.content)
        except (httpx.HTTPError, ValidationError, ValueError, KeyError, TypeError) as exc:
            raise OCRRuntimeError("The receipt analysis worker is unavailable.") from exc
        if result.receipt.transaction is not None:
            result.receipt.transaction.ocr_evidence_selected = result.evidence_selected
        return result.receipt


def create_worker(
    *, token: str | None = None, openai_key: str | None = None, jev_key: str | None = None,
) -> FastAPI:
    values = {**dotenv_values(Path(__file__).resolve().parents[1] / ".env", interpolate=False), **os.environ}
    token = token if token is not None else values.get("RECEIPT_WORKER_TOKEN")
    if not token:
        raise ValueError("Set RECEIPT_WORKER_TOKEN on the worker.")
    expected = f"Bearer {token}".encode()
    openai_key = openai_key if openai_key is not None else values.get("OPENAI_API_KEY") or ""
    jev_key = jev_key if jev_key is not None else values.get("TYPESAFE_API_KEY") or ""
    settings = ExtractionSettings.from_settings(values)
    if values.get("RECEIPT_OCR_PRELOAD") == "1":
        warm_ocr()
    worker = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    slot = asyncio.Lock()

    @worker.get("/health")
    def health():
        return {"ok": True}

    @worker.post("/analyze", response_model=WorkerResult)
    async def analyze(request: Request, share: bool = False):
        if not hmac.compare_digest(request.headers.get("authorization", "").encode(), expected):
            return error(401, "unauthorized", "Worker authorization failed.")
        if image_mime(request) not in UPLOAD_TYPES:
            return error(415, "unsupported_image", "Choose a JPEG, PNG, WebP, or AVIF image.")
        if slot.locked():
            return error(503, "scan_busy", "Another receipt is being scanned.", **{"Retry-After": "5"})
        async with slot:
            try:
                image = await read_image(request)
                if not image:
                    return error(422, "empty_image", "Choose a readable receipt image.")
                receipt = await run_in_threadpool(
                    analyze_receipt, image, jev_key, share=share, openai_key=openai_key, settings=settings,
                )
            except UploadTooLarge:
                return error(413, "image_too_large", "That image is too large.")
            except TimeoutError:
                return error(408, "upload_timeout", "The image took too long to upload.")
            except ReceiptRejected as exc:
                return error(422, exc.code, str(exc))
            except OCRRuntimeError:
                return error(503, "ocr_unavailable", "OCR is unavailable. Try again shortly.")
        return WorkerResult(
            receipt=receipt, evidence_selected=bool(receipt.transaction and receipt.transaction.ocr_evidence_selected),
        )

    return worker
