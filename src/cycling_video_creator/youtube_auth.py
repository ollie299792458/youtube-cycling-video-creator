"""OAuth 2.0 authentication helper for YouTube Data API v3."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger(__name__)

YOUTUBE_UPLOAD_SCOPES: Sequence[str] = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
)


def get_credentials(
    client_secrets_file: Path,
    token_file: Path,
    open_browser: bool = False,
) -> Any:
    """Load, refresh, or interactively obtain OAuth 2.0 credentials for YouTube uploads."""
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        raise RuntimeError(
            "YouTube upload dependencies are not installed. "
            "Run: pip install google-api-python-client google-auth-oauthlib google-auth-httplib2"
        ) from exc

    creds = None
    if token_file.is_file():
        creds = Credentials.from_authorized_user_file(str(token_file), list(YOUTUBE_UPLOAD_SCOPES))
        if not creds.has_scopes(list(YOUTUBE_UPLOAD_SCOPES)):
            logger.info("Existing YouTube OAuth token is missing required scopes; re-authenticating...")
            creds = None

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        logger.info("Refreshing expired YouTube OAuth token...")
        try:
            creds.refresh(Request())
        except Exception as exc:
            logger.warning("YouTube OAuth token refresh failed (%s); starting fresh OAuth flow...", exc)
            creds = None

    if not creds or not creds.valid:
        if not client_secrets_file.is_file():
            raise FileNotFoundError(
                f"YouTube OAuth client secrets file not found: {client_secrets_file}. "
                "Download OAuth 2.0 Desktop App credentials from Google Cloud Console."
            )
        logger.info("Starting OAuth 2.0 flow using %s...", client_secrets_file)
        flow = InstalledAppFlow.from_client_secrets_file(
            str(client_secrets_file),
            scopes=list(YOUTUBE_UPLOAD_SCOPES),
        )
        creds = flow.run_local_server(port=0, open_browser=open_browser)

    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(creds.to_json(), encoding="utf-8")
    logger.info("Saved YouTube OAuth token to %s", token_file)
    return creds


def build_youtube_service(
    client_secrets_file: Path,
    token_file: Path,
    open_browser: bool = False,
) -> Any:
    """Build an authenticated YouTube Data API v3 resource."""
    try:
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise RuntimeError(
            "google-api-python-client is not installed. "
            "Run: pip install google-api-python-client google-auth-oauthlib google-auth-httplib2"
        ) from exc

    creds = get_credentials(
        client_secrets_file=client_secrets_file,
        token_file=token_file,
        open_browser=open_browser,
    )
    return build("youtube", "v3", credentials=creds)
