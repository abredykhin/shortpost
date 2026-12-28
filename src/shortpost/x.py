"""Pure-stdlib RFC 5849 OAuth 1.0a HMAC-SHA1 signer and X chunked video publisher."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.parse
from typing import Any, Dict, Iterable, List, Optional, Tuple

from shortpost.config import ShortpostError
from shortpost.http import (
    compute_chunk_ranges,
    encode_multipart_form_data,
    http_json,
    http_request,
)
from shortpost.probe import VideoInfo

X_MEDIA_UPLOAD_BASE = "https://api.x.com/2/media/upload"
X_MEDIA_UPLOAD_INIT_URL = f"{X_MEDIA_UPLOAD_BASE}/initialize"
X_TWEETS_URL = "https://api.x.com/2/tweets"
X_CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB chunks for X v2 APPEND


def oauth1_percent_encode(value: Any) -> str:
    return urllib.parse.quote(str(value), safe="-._~")


def oauth1_signature_base_string(
    method: str,
    url: str,
    params: Iterable[Tuple[str, str]],
) -> str:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"
    else:
        netloc = host
    path = parsed.path or "/"
    base_url = f"{scheme}://{netloc}{path}"

    all_params: List[Tuple[str, str]] = []
    if parsed.query:
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
            all_params.append((k, v))
    for k, v in params:
        if k != "oauth_signature":
            all_params.append((str(k), str(v)))

    encoded_pairs = sorted(
        (oauth1_percent_encode(k), oauth1_percent_encode(v)) for k, v in all_params
    )
    param_str = "&".join(f"{k}={v}" for k, v in encoded_pairs)
    return "&".join(
        [
            method.upper(),
            oauth1_percent_encode(base_url),
            oauth1_percent_encode(param_str),
        ]
    )


def oauth1_sign_hmac_sha1(
    method: str,
    url: str,
    consumer_secret: str,
    token_secret: str,
    params: Iterable[Tuple[str, str]],
) -> str:
    base_string = oauth1_signature_base_string(method, url, params)
    signing_key = (
        f"{oauth1_percent_encode(consumer_secret)}&{oauth1_percent_encode(token_secret)}"
    )
    digest = hmac.new(
        signing_key.encode("ascii"),
        base_string.encode("ascii"),
        hashlib.sha1,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def build_oauth1_header(
    method: str,
    url: str,
    consumer_key: str,
    consumer_secret: str,
    access_token: str,
    access_token_secret: str,
    body_params: Optional[Dict[str, str]] = None,
    nonce: Optional[str] = None,
    timestamp: Optional[str] = None,
) -> str:
    """Build an RFC 5849 OAuth 1.0a HMAC-SHA1 Authorization header."""
    oauth_params: Dict[str, str] = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": nonce if nonce is not None else secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": timestamp if timestamp is not None else str(int(time.time())),
        "oauth_token": access_token,
        "oauth_version": "1.0",
    }
    sign_params: List[Tuple[str, str]] = list(oauth_params.items())
    if body_params:
        sign_params.extend((str(k), str(v)) for k, v in body_params.items())

    signature = oauth1_sign_hmac_sha1(
        method=method,
        url=url,
        consumer_secret=consumer_secret,
        token_secret=access_token_secret,
        params=sign_params,
    )
    oauth_params["oauth_signature"] = signature
    header_items = ", ".join(
        f'{oauth1_percent_encode(k)}="{oauth1_percent_encode(v)}"'
        for k, v in sorted(oauth_params.items())
    )
    return f"OAuth {header_items}"


def _build_x_auth_header(
    method: str,
    url: str,
    env: Dict[str, str],
) -> Tuple[str, Tuple[str, ...]]:
    """Return (Authorization header, extra_secrets) using OAuth 2.0 Bearer or OAuth 1.0a."""
    oauth2_token = env.get("X_OAUTH2_ACCESS_TOKEN", "").strip()
    if oauth2_token:
        return f"Bearer {oauth2_token}", (oauth2_token,)

    api_key = env.get("X_API_KEY", "").strip()
    api_secret = env.get("X_API_SECRET", "").strip()
    access_token = env.get("X_ACCESS_TOKEN", "").strip()
    access_token_secret = env.get("X_ACCESS_TOKEN_SECRET", "").strip()
    if not all([api_key, api_secret, access_token, access_token_secret]):
        raise ShortpostError(
            "Missing X credentials (set X_OAUTH2_ACCESS_TOKEN with tweet.write+media.write, "
            "or OAuth 1.0a X_API_KEY, X_API_SECRET, X_ACCESS_TOKEN, X_ACCESS_TOKEN_SECRET)."
        )
    header = build_oauth1_header(
        method,
        url,
        api_key,
        api_secret,
        access_token,
        access_token_secret,
        body_params=None,
    )
    return header, (api_key, api_secret, access_token, access_token_secret)


def publish_x_video(
    video: VideoInfo,
    caption: str,
    env: Dict[str, str],
    poll_timeout: float = 300.0,
    chunk_size: int = X_CHUNK_SIZE,
) -> Tuple[str, str]:
    """Upload video via X API v2 chunked media upload and publish via POST /2/tweets."""
    # 1. INIT (POST /2/media/upload/initialize)
    init_auth, secrets_tuple = _build_x_auth_header("POST", X_MEDIA_UPLOAD_INIT_URL, env)
    init_body = json.dumps(
        {
            "total_bytes": video.size_bytes,
            "media_type": "video/mp4",
            "media_category": "tweet_video",
        }
    ).encode("utf-8")
    _, _, init_resp = http_json(
        "POST",
        X_MEDIA_UPLOAD_INIT_URL,
        headers={
            "Authorization": init_auth,
            "Content-Type": "application/json; charset=UTF-8",
        },
        data=init_body,
        timeout=60,
        env=env,
        extra_secrets=secrets_tuple,
    )
    init_data = init_resp.get("data") if isinstance(init_resp.get("data"), dict) else init_resp
    media_id = str(
        init_data.get("id")
        or init_data.get("media_id_string")
        or init_data.get("media_id")
        or ""
    )
    if not media_id:
        raise ShortpostError("X media INIT did not return a media ID.")

    # 2. APPEND (4 MB chunks via multipart/form-data to /2/media/upload/{id}/append)
    append_url = f"{X_MEDIA_UPLOAD_BASE}/{urllib.parse.quote(media_id, safe='')}/append"
    chunks = compute_chunk_ranges(video.size_bytes, chunk_size)
    with video.path.open("rb") as fh:
        for seg_idx, offset, length in chunks:
            fh.seek(offset)
            chunk_bytes = fh.read(length)
            content_type, body_bytes = encode_multipart_form_data(
                fields=[
                    ("segment_index", str(seg_idx)),
                ],
                files=[
                    ("media", f"chunk_{seg_idx}.mp4", chunk_bytes, "application/octet-stream"),
                ],
            )
            append_auth, _ = _build_x_auth_header("POST", append_url, env)
            http_request(
                "POST",
                append_url,
                headers={
                    "Authorization": append_auth,
                    "Content-Type": content_type,
                },
                data=body_bytes,
                timeout=180,
                env=env,
                extra_secrets=secrets_tuple,
            )

    # 3. FINALIZE (POST /2/media/upload/{id}/finalize)
    finalize_url = f"{X_MEDIA_UPLOAD_BASE}/{urllib.parse.quote(media_id, safe='')}/finalize"
    fin_auth, _ = _build_x_auth_header("POST", finalize_url, env)
    _, _, fin_resp = http_json(
        "POST",
        finalize_url,
        headers={"Authorization": fin_auth},
        data=b"",
        timeout=60,
        env=env,
        extra_secrets=secrets_tuple,
    )
    fin_data = fin_resp.get("data") if isinstance(fin_resp.get("data"), dict) else fin_resp

    # 4. Poll STATUS if async processing_info is present
    proc_info = fin_data.get("processing_info")
    deadline = time.monotonic() + poll_timeout
    while isinstance(proc_info, dict):
        state = str(proc_info.get("state") or "").lower()
        if state == "succeeded":
            break
        if state == "failed":
            err = proc_info.get("error") or {}
            raise ShortpostError(
                f"X media processing failed for {media_id}: {err.get('message') or err}"
            )
        if time.monotonic() >= deadline:
            raise ShortpostError(
                f"Timed out waiting for X video processing (media_id={media_id}, state={state})."
            )
        wait_secs = max(1, min(30, int(proc_info.get("check_after_secs", 5))))
        time.sleep(wait_secs)

        status_url = (
            f"{X_MEDIA_UPLOAD_BASE}?command=STATUS&media_id={urllib.parse.quote(media_id, safe='')}"
        )
        status_auth, _ = _build_x_auth_header("GET", status_url, env)
        _, _, status_resp = http_json(
            "GET",
            status_url,
            headers={"Authorization": status_auth},
            timeout=30,
            env=env,
            extra_secrets=secrets_tuple,
        )
        status_data = status_resp.get("data") if isinstance(status_resp.get("data"), dict) else status_resp
        proc_info = status_data.get("processing_info")

    # 5. Create Post via API v2
    tweet_body = json.dumps(
        {"text": caption, "media": {"media_ids": [media_id]}}, ensure_ascii=False
    ).encode("utf-8")
    tweet_auth, _ = _build_x_auth_header("POST", X_TWEETS_URL, env)
    _, _, tweet_resp = http_json(
        "POST",
        X_TWEETS_URL,
        headers={
            "Authorization": tweet_auth,
            "Content-Type": "application/json; charset=UTF-8",
        },
        data=tweet_body,
        timeout=60,
        env=env,
        extra_secrets=secrets_tuple,
    )
    tweet_id = str((tweet_resp.get("data") or {}).get("id") or "")
    if not tweet_id:
        raise ShortpostError("X POST /2/tweets did not return a post ID.")
    return tweet_id, f"https://x.com/i/web/status/{tweet_id}"
