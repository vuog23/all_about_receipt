"""Receipt endpoints for scanning and managing history."""

import asyncio
import logging
from collections.abc import Callable
from contextlib import nullcontext
from hashlib import sha256
from typing import Annotated, Literal
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from ai.ocr.content_filter.selection import ExtractionSettings
from ai.ocr.receipt_scanner import OCRRuntimeError
from ai.ocr.tag_assignment.spending_tags import SPENDING_TAGS

from . import db
from .http import Data, error
from .receipt_drafts import DraftReference, DraftTokens, ReceiptDraftEdit, ScannedDraft
from .receipt_upload import (
    MAX_IMAGE_BYTES,
    UPLOAD_TYPES,
    UploadTooLarge,
    image_mime,
    read_image,
)
from .receipt_worker import ReceiptWorker, WorkerBusy
from .receipts import (
    ReceiptEdit,
    ReceiptRejected,
    ReceiptScan,
    SavedReceipt,
    SavedReceiptDetail,
    TextRow,
    analyze_receipt,
    apply_receipt_edit,
)

RECEIPTS = "/api/v1/receipts"
logger = logging.getLogger(__name__)


def scan_busy() -> Response:
    return error(503, "scan_busy", "Another receipt is being scanned. Try again shortly.", **{"Retry-After": "5"})


def receipt_router(
    database_url: str, jev_key: str, receipt_owner: Callable[..., bytes], tokens: DraftTokens,
    openai_key: str, settings: ExtractionSettings, *, worker: ReceiptWorker | None = None,
    max_upload_bytes: int = MAX_IMAGE_BYTES,
) -> APIRouter:
    router = APIRouter()
    owner_dep = Depends(receipt_owner)
    # shortcut: one local OCR slot, use the receipt worker for hosted requests.
    scan_slot = asyncio.Lock()

    def archive(result: ReceiptScan, owner: bytes, image_digest: bytes, response: Response) -> bool:
        if result.transaction is None or not database_url:
            return False
        try:
            stored = db.save_receipt(database_url, owner, image_digest, result)
        except psycopg.Error:
            logger.warning("Receipt database write failed")
            return False
        saved = SavedReceipt.model_validate(stored)
        result.id, result.created_at, result.tag = saved.id, saved.created_at, saved.tag
        result.transaction, result.validation = saved.transaction, saved.validation
        if stored.get("rows") is not None:
            result.rows = [TextRow.model_validate(row) for row in stored["rows"]]
        result.edit_revision = saved.revision_token()
        response.headers["Location"] = f"{RECEIPTS}/{saved.id}"
        return True

    @router.post(f"{RECEIPTS}/preview/edit", response_model=Data[ReceiptScan])
    def edit_preview(draft: ReceiptDraftEdit, owner: bytes = owner_dep):
        scanned = tokens.read(draft.draft_token, "receipt", owner, ScannedDraft)
        if scanned.receipt.transaction is None:
            return error(422, "invalid_receipt_edit", "This preview has no extracted receipt details.")
        apply_receipt_edit(scanned.receipt, draft.edit)
        scanned.edited = True
        scanned.receipt.draft_token = tokens.issue("receipt", owner, scanned)
        return {"data": scanned.receipt}

    @router.post(f"{RECEIPTS}/archive", response_model=Data[ReceiptScan], status_code=201)
    def archive_preview(draft: DraftReference, response: Response, owner: bytes = owner_dep):
        scanned = tokens.read(draft.draft_token, "receipt", owner, ScannedDraft)
        if scanned.receipt.transaction is not None:
            scanned.receipt.transaction.manually_edited = scanned.edited
            scanned.receipt.transaction.ocr_evidence_selected = scanned.evidence_selected
        if not archive(scanned.receipt, owner, bytes.fromhex(scanned.image_digest), response):
            return error(503, "storage_unavailable", "Could not save the receipt.")
        return {"data": scanned.receipt}

    @router.get(RECEIPTS, response_model=Data[list[SavedReceipt]])
    def history(limit: Annotated[int, Query(ge=1, le=50)] = 20, owner: bytes = owner_dep):
        try:
            records = db.list_receipts(database_url, owner, limit)
        except psycopg.Error:
            logger.warning("Receipt history database query failed")
            return error(503, "storage_unavailable", "Receipt history is unavailable.")
        return {"data": [SavedReceiptDetail.from_record(record) for record in records]}

    @router.get("/api/v1/receipt-categories", response_model=Data[list[str]])
    def receipt_categories():
        return {"data": SPENDING_TAGS}

    @router.get(f"{RECEIPTS}/{{receipt_id}}", response_model=Data[SavedReceiptDetail])
    def detail(receipt_id: UUID, owner: bytes = owner_dep):
        try:
            receipt = db.get_receipt(database_url, owner, receipt_id)
        except psycopg.Error:
            logger.warning("Receipt detail database query failed")
            return error(503, "storage_unavailable", "Receipt history is unavailable.")
        if receipt:
            return {"data": SavedReceiptDetail.from_record(receipt)}
        return error(404, "receipt_not_found", "Receipt not found.")

    @router.delete(f"{RECEIPTS}/{{receipt_id}}", status_code=204)
    def remove_receipt(receipt_id: UUID, owner: bytes = owner_dep):
        if not database_url:
            return error(503, "storage_unavailable", "Receipt history is unavailable.")
        if not db.delete_receipt(database_url, owner, receipt_id):
            return error(404, "receipt_not_found", "Receipt not found.")
        return Response(status_code=204)

    @router.put(f"{RECEIPTS}/{{receipt_id}}", response_model=Data[SavedReceiptDetail])
    def edit_receipt(receipt_id: UUID, edit: ReceiptEdit, owner: bytes = owner_dep):
        if not database_url:
            return error(503, "storage_unavailable", "Receipt history is unavailable.")
        try:
            previous = db.get_receipt(database_url, owner, receipt_id)
            if previous is None:
                return error(404, "receipt_not_found", "Receipt not found.")
            receipt = SavedReceiptDetail.from_record(previous)
            saved = None
            if edit.edit_revision is None or edit.edit_revision == receipt.edit_revision:
                apply_receipt_edit(receipt, edit)
                saved = db.update_receipt(database_url, owner, receipt, previous)
        except psycopg.Error:
            logger.warning("Receipt edit database write failed")
            return error(503, "storage_unavailable", "Could not save the receipt.")
        if saved is None:
            return error(409, "receipt_changed", "The receipt changed. Reopen it before saving.")
        return {"data": saved}

    @router.post(
        RECEIPTS, response_model=Data[ReceiptScan],
        responses={201: {"model": Data[ReceiptScan], "description": "Scanned and explicitly archived"}},
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    mime: {"schema": {"type": "string", "format": "binary"}} for mime in UPLOAD_TYPES
                },
            }
        },
    )
    async def upload(
        request: Request, response: Response, mode: Literal["archive", "preview", "share"] = "preview",
        owner: bytes = owner_dep,
    ):
        mime = image_mime(request)
        if mime not in UPLOAD_TYPES:
            return error(415, "unsupported_image", "Choose a JPEG, PNG, WebP, or AVIF image.")
        if worker is None and scan_slot.locked():
            return scan_busy()
        share = mode in ("preview", "share")
        async with scan_slot if worker is None else nullcontext():
            try:
                image = await read_image(request, max_upload_bytes)
                if not image:
                    return error(422, "empty_image", "Choose a readable receipt image.")
                if worker is None:
                    result = await run_in_threadpool(
                        analyze_receipt, image, jev_key, share=share, openai_key=openai_key, settings=settings,
                    )
                else:
                    result = await run_in_threadpool(worker.analyze, image, mime, share=share)
            except UploadTooLarge:
                return error(413, "image_too_large", "Choose a smaller image.")
            except WorkerBusy:
                return scan_busy()
            except TimeoutError:
                return error(408, "upload_timeout", "The image took too long to upload. Try again.")
            except ReceiptRejected as exc:
                return error(422, exc.code, str(exc))
            except OCRRuntimeError:
                logger.warning("Receipt OCR engine failed")
                return error(503, "ocr_unavailable", "OCR is unavailable. Try again shortly.")

        if mode == "share":
            response.status_code = 200
            return {"data": result}

        image_digest = sha256(image)
        if mode == "preview":
            if result.transaction is not None:
                result.draft_token = tokens.issue("receipt", owner, ScannedDraft(
                    receipt=result, image_digest=image_digest.hexdigest(), share_id=uuid4(),
                    evidence_selected=result.transaction.ocr_evidence_selected,
                ))
            response.status_code = 200
            return {"data": result}

        if await run_in_threadpool(archive, result, owner, image_digest.digest(), response):
            response.status_code = 201
            return {"data": result}

        if result.transaction is not None:
            result.warnings.append("storage_unavailable")
        response.status_code = 200
        return {"data": result}

    return router
