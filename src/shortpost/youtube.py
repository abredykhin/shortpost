"""YouTube Data API v3 resumable Shorts upload, native scheduling, and OAuth2 loopback."""

from __future__ import annotations

import datetime as dt
import json
import secrets
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from shortpost.config import (
    ShortpostError,
    atomic_write_secret,
    format_iso_utc,
    parse_iso_datetime,
    utc_now,
)
from shortpost.http import compute_chunk_ranges, http_json, http_request
from shortpost.probe import VideoInfo

YOUTUBE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
YOUTUBE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_UPLOAD_URL = (
    "https://www.googleapis.com/upload/youtube/v3/videos"
    "?uploadType=resumable&part=snippet,status"
)
YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
YOUTUBE_CHUNK_SIZE = 8 * 1024 * 1024  # 8 MB (multiple of 256 KB)


def refresh_youtube_access_token(
    env: Dict[str, str],
    token_path: Path,
    now: Optional[dt.datetime] = None,
) -> str:
    """Return a valid YouTube OAuth2 access token, refreshing if needed."""
    if not token_path.exists():
        raise ShortpostError(
            f"YouTube OAuth token file not found at {token_path}. Run 'shortpost auth youtube' first."
        )
    token_data = json.loads(token_path.read_text(encoding="utf-8"))
    current = now if now is not None else utc_now()
    access_token = token_data.get("access_token")
    expires_at_str = token_data.get("expires_at")
    if access_token and isinstance(expires_at_str, str):
        try:
            expires_at = parse_iso_datetime(expires_at_str)
            if (expires_at - current).total_seconds() > 120:
                return str(access_token)
        except ValueError:
            pass

    refresh_token = token_data.get("refresh_token")
    if not refresh_token:
        raise ShortpostError(
            "YouTube token is expired and has no refresh_token. Re-run 'shortpost auth youtube'."
        )

    client_id = env.get("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = env.get("YOUTUBE_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise ShortpostError("Missing YOUTUBE_CLIENT_ID or YOUTUBE_CLIENT_SECRET in profile .env.")

    body = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")

    _, _, refreshed = http_json(
        "POST",
        YOUTUBE_TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=body,
        env=env,
        extra_secrets=(refresh_token, str(access_token or "")),
    )
    new_access = refreshed.get("access_token")
    if not new_access:
        raise ShortpostError("Google token refresh did not return an access_token.")

    expires_in = int(refreshed.get("expires_in", 3600))
    token_data["access_token"] = new_access
    token_data["expires_at"] = format_iso_utc(current + dt.timedelta(seconds=expires_in))
    token_data["updated_at"] = format_iso_utc(current)
    if refreshed.get("refresh_token"):
        token_data["refresh_token"] = refreshed["refresh_token"]
    atomic_write_secret(token_path, json.dumps(token_data, indent=2) + "\n")
    return str(new_access)


def publish_youtube_short(
    video: VideoInfo,
    title: str,
    caption: str,
    tags: List[str],
    privacy: str,
    publish_at: Optional[str],
    env: Dict[str, str],
    token_path: Path,
    chunk_size: int = YOUTUBE_CHUNK_SIZE,
) -> Tuple[str, str]:
    """Upload a video to YouTube via Data API v3 resumable chunked upload."""
    access_token = refresh_youtube_access_token(env, token_path)
    effective_privacy = "private" if publish_at else privacy
    snippet: Dict[str, Any] = {
        "title": title,
        "description": caption,
        "categoryId": "22",
    }
    if tags:
        snippet["tags"] = tags
    status_obj: Dict[str, Any] = {
        "privacyStatus": effective_privacy,
        "selfDeclaredMadeForKids": False,
    }
    if publish_at:
        status_obj["publishAt"] = format_iso_utc(parse_iso_datetime(publish_at))

    init_body = json.dumps({"snippet": snippet, "status": status_obj}).encode("utf-8")
    _, init_headers, _ = http_request(
        "POST",
        YOUTUBE_UPLOAD_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(video.size_bytes),
            "X-Upload-Content-Type": "video/mp4",
        },
        data=init_body,
        timeout=60,
        env=env,
        extra_secrets=(access_token,),
    )
    upload_url = init_headers.get("location")
    if not upload_url:
        raise ShortpostError("YouTube resumable upload did not return a Location header.")

    chunks = compute_chunk_ranges(video.size_bytes, chunk_size)
    final_payload: Optional[Dict[str, Any]] = None
    with video.path.open("rb") as fh:
        for _, offset, length in chunks:
            fh.seek(offset)
            chunk_bytes = fh.read(length)
            end_byte = offset + len(chunk_bytes) - 1
            headers = {
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "video/mp4",
                "Content-Length": str(len(chunk_bytes)),
                "Content-Range": f"bytes {offset}-{end_byte}/{video.size_bytes}",
            }
            status, _, resp_bytes = http_request(
                "PUT",
                upload_url,
                headers=headers,
                data=chunk_bytes,
                timeout=300,
                env=env,
                extra_secrets=(access_token,),
                allow_statuses=(308,),
            )
            if status in (200, 201):
                final_payload = json.loads(resp_bytes.decode("utf-8"))
                break
            if status != 308:
                raise ShortpostError(f"Unexpected HTTP {status} during YouTube chunk upload.")

    if not final_payload or not final_payload.get("id"):
        raise ShortpostError("YouTube upload finished without returning a video ID.")
    video_id = str(final_payload["id"])
    return video_id, f"https://youtube.com/shorts/{video_id}"


def run_youtube_oauth_loopback(
    profile: str,
    env: Dict[str, str],
    token_path: Path,
    port: int = 0,
    open_browser: bool = True,
    timeout: float = 180.0,
    on_ready: Optional[Callable[[str, str], None]] = None,
) -> Dict[str, Any]:
    """Run local 127.0.0.1 OAuth2 loopback authorization and save token JSON (0600)."""
    client_id = env.get("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = env.get("YOUTUBE_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise ShortpostError("YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET must be set in your profile .env.")

    state = secrets.token_urlsafe(24)
    result_box: Dict[str, Optional[str]] = {"code": None, "error": None}
    done_event = threading.Event()

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"Not found")
                return
            qs = urllib.parse.parse_qs(parsed.query)
            got_state = (qs.get("state") or [""])[0]
            if got_state != state:
                result_box["error"] = "OAuth state mismatch."
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b"OAuth state mismatch. Return to your terminal.")
                done_event.set()
                return
            if "error" in qs:
                result_box["error"] = (qs.get("error") or ["unknown"])[0]
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b"Authorization declined or failed. Return to your terminal.")
                done_event.set()
                return
            code = (qs.get("code") or [""])[0]
            if not code:
                result_box["error"] = "Missing authorization code in callback."
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b"Missing code parameter.")
                done_event.set()
                return
            result_box["code"] = code
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h2>YouTube authorization received.</h2>"
                b"<p>You can close this tab and return to your terminal.</p></body></html>"
            )
            done_event.set()

        def log_message(self, format: str, *msg_args: Any) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", int(port)), CallbackHandler)
    actual_port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{actual_port}/callback"

    auth_query = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": YOUTUBE_SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
    )
    auth_url = f"{YOUTUBE_AUTH_URL}?{auth_query}"

    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    try:
        if on_ready is not None:
            on_ready(redirect_uri, auth_url)
        else:
            print(f"Listening for Google OAuth callback on {redirect_uri}")
            print(f"Open this URL in your browser to authorize profile '{profile}':")
            print(auth_url)
        if open_browser:
            webbrowser.open(auth_url)
        if not done_event.wait(timeout=timeout):
            raise ShortpostError(f"Timed out after {int(timeout)}s waiting for Google OAuth callback.")
    finally:
        server.shutdown()
        server.server_close()

    if result_box["error"]:
        raise ShortpostError(f"YouTube OAuth failed: {result_box['error']}")
    auth_code = result_box["code"]
    assert auth_code is not None

    exchange_body = urllib.parse.urlencode(
        {
            "code": auth_code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    ).encode("utf-8")

    _, _, tok_resp = http_json(
        "POST",
        YOUTUBE_TOKEN_URL,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data=exchange_body,
        env=env,
        extra_secrets=(auth_code,),
    )
    access_token = tok_resp.get("access_token")
    refresh_token = tok_resp.get("refresh_token")
    if not access_token:
        raise ShortpostError("Google token exchange did not return an access_token.")

    if not refresh_token and token_path.exists():
        try:
            old = json.loads(token_path.read_text(encoding="utf-8"))
            refresh_token = old.get("refresh_token")
        except json.JSONDecodeError:
            pass

    now = utc_now()
    expires_in = int(tok_resp.get("expires_in", 3600))
    saved_obj: Dict[str, Any] = {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": tok_resp.get("token_type", "Bearer"),
        "scope": tok_resp.get("scope", YOUTUBE_SCOPE),
        "expires_at": format_iso_utc(now + dt.timedelta(seconds=expires_in)),
        "updated_at": format_iso_utc(now),
    }
    atomic_write_secret(token_path, json.dumps(saved_obj, indent=2) + "\n")
    return saved_obj
