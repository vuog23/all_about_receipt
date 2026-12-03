from uuid import UUID

from fastapi.testclient import TestClient

from ai.ocr.content_filter.selection import ExtractionSettings
from backend.auth import ACCOUNT_COOKIE
from backend.main import create_app

ORIGIN = "http://testserver"
USER = UUID(int=11)
TOKEN = "a" * 43
LEGACY_EXTRACTION = ExtractionSettings(provider="legacy_jev")


def workspace_client(
    *, database_url="fixture", jev_key="", openai_key="", signed_in=True,
    extraction_settings=LEGACY_EXTRACTION,
):
    return TestClient(create_app(
        database_url=database_url, jev_key=jev_key, supabase_url="https://example.supabase.co",
        supabase_key="fixture", app_origin=ORIGIN, openai_key=openai_key, extraction_settings=extraction_settings,
    ), headers={"Origin": ORIGIN}, cookies={ACCOUNT_COOKIE: TOKEN} if signed_in else {})
