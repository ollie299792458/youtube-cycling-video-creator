"""OAuth 2.0 authentication helper for YouTube Data API v3."""

from __future__ import annotations

import logging
import os
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional, Sequence

logger = logging.getLogger(__name__)

YOUTUBE_UPLOAD_SCOPES: Sequence[str] = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
)


def _run_threaded_local_server(flow: Any, open_browser: bool = False) -> Any:
    """
    Run a multi-threaded localhost OAuth callback server so idle browser preconnect
    sockets never block the real authorization redirect (unlike single-threaded wsgiref).
    """
    captured: dict[str, Optional[str]] = {"path": None}
    lock = threading.Lock()

    class _OAuthCallbackHandler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)
            if "code" in params or "error" in params:
                with lock:
                    if captured["path"] is None:
                        captured["path"] = self.path
                body = (
                    b"<html><body><h2>Authorization complete!</h2>"
                    b"<p>You may close this window.</p></body></html>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                body = b"Waiting for OAuth callback."
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _OAuthCallbackHandler)
    server.daemon_threads = True
    port = server.server_address[1]
    flow.redirect_uri = f"http://localhost:{port}/"
    auth_url, _ = flow.authorization_url(access_type="offline", prompt="consent")
    logger.info("Please visit this URL to authorize this application: %s", auth_url)
    print(f"Please visit this URL to authorize this application: {auth_url}", flush=True)
    if open_browser:
        webbrowser.open(auth_url)

    try:
        server.serve_forever()
    finally:
        server.server_close()

    if not captured["path"]:
        raise RuntimeError("No OAuth callback received.")

    callback_url = f"http://localhost:{port}{captured['path']}"
    prev_insecure = os.environ.get("OAUTHLIB_INSECURE_TRANSPORT")
    os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
    try:
        flow.fetch_token(authorization_response=callback_url)
    finally:
        if prev_insecure is None:
            os.environ.pop("OAUTHLIB_INSECURE_TRANSPORT", None)
        else:
            os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = prev_insecure
    return flow.credentials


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
        creds = _run_threaded_local_server(flow, open_browser=open_browser)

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
