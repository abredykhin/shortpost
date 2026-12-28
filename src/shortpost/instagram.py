"""Meta Graph API v22.0 Instagram Reels publisher and token diagnostics."""

from __future__ import annotations

import datetime as dt
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from shortpost.config import (
    ShortpostError,
    format_iso_utc,
    parse_iso_datetime,
    utc_now,
)
from shortpost.http import http_json
from shortpost.probe import VideoInfo
from shortpost.r2 import r2_delete_object, r2_upload_video

META_GRAPH_BASE = "https://graph.facebook.com/v22.0"


def inspect_instagram_token_status(
    env: Dict[str, str], now: Optional[dt.datetime] = None
) -> Dict[str, Any]:
    """Return structured status for Instagram credentials and token expiry."""
    current = now if now is not None else utc_now()
    missing = [k for k in ("IG_USER_ID", "IG_ACCESS_TOKEN") if not env.get(k)]
    expiry_raw = env.get("IG_TOKEN_EXPIRES_AT", "").strip()
    days_remaining: Optional[float] = None
    expired = False
    expiry_summary: Optional[str] = None

    if expiry_raw:
        try:
            exp = parse_iso_datetime(expiry_raw)
            days_remaining = round((exp - current).total_seconds() / 86400.0, 1)
            expired = days_remaining <= 0
            state = f"{days_remaining:.1f} days remaining" if not expired else "EXPIRED"
            expiry_summary = f"{format_iso_utc(exp)} ({state})"
        except ValueError:
            expiry_summary = f"unparseable ({expiry_raw})"
    elif env.get("IG_ACCESS_TOKEN"):
        expiry_summary = "unknown (run 'shortpost auth instagram' to track 60-day expiry)"

    return {
        "configured": not missing,
        "missing": missing,
        "ig_user_id": env.get("IG_USER_ID") or None,
        "token_expiry": expiry_summary,
        "days_remaining": days_remaining,
        "expired": expired,
    }


def exchange_instagram_token(
    short_token: str,
    env: Dict[str, str],
    now: Optional[dt.datetime] = None,
) -> Tuple[str, str, List[Dict[str, str]]]:
    """Exchange a short-lived Meta token for a 60-day token and discover IG accounts."""
    app_id = env.get("META_APP_ID", "").strip()
    app_secret = env.get("META_APP_SECRET", "").strip()
    if not app_id or not app_secret:
        raise ShortpostError("META_APP_ID and META_APP_SECRET must be set in your profile .env.")

    cleaned_token = short_token.strip()
    if not cleaned_token:
        raise ShortpostError("--short-token cannot be empty.")

    qs = urllib.parse.urlencode(
        {
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": cleaned_token,
        }
    )
    _, _, exchange_resp = http_json(
        "GET",
        f"{META_GRAPH_BASE}/oauth/access_token?{qs}",
        env=env,
        extra_secrets=(cleaned_token,),
    )
    long_token = str(exchange_resp.get("access_token") or "")
    if not long_token:
        raise ShortpostError("Meta token exchange did not return a long-lived access_token.")

    current = now if now is not None else utc_now()
    expires_in = int(exchange_resp.get("expires_in", 60 * 86400))
    expires_at = format_iso_utc(current + dt.timedelta(seconds=expires_in))

    _, _, pages_resp = http_json(
        "GET",
        f"{META_GRAPH_BASE}/me/accounts?fields=id,name,instagram_business_account{{id,username,name}}",
        headers={"Authorization": f"Bearer {long_token}"},
        env=env,
        extra_secrets=(cleaned_token, long_token),
    )
    pages = pages_resp.get("data") or []
    discovered: List[Dict[str, str]] = []
    for page in pages:
        ig = page.get("instagram_business_account") or {}
        ig_id = str(ig.get("id") or "")
        if ig_id:
            discovered.append(
                {
                    "page_name": str(page.get("name") or "(unnamed page)"),
                    "page_id": str(page.get("id") or ""),
                    "ig_id": ig_id,
                    "ig_user": str(ig.get("username") or ""),
                }
            )
    return long_token, expires_at, discovered


def publish_instagram_reel(
    video: VideoInfo,
    caption: str,
    profile: str,
    env: Dict[str, str],
    video_url: Optional[str],
    cleanup_r2: bool,
    poll_interval: float = 5.0,
    poll_timeout: float = 300.0,
) -> Tuple[str, str, Optional[str]]:
    """Create, poll, and publish an Instagram Reel via Meta Graph API v22.0."""
    ig_user_id = env.get("IG_USER_ID", "").strip()
    access_token = env.get("IG_ACCESS_TOKEN", "").strip()
    if not ig_user_id or not access_token:
        raise ShortpostError("Missing IG_USER_ID or IG_ACCESS_TOKEN in profile .env.")

    uploaded_r2_key: Optional[str] = None
    cleanup_note: Optional[str] = None
    effective_url = video_url
    if not effective_url:
        uploaded_r2_key, effective_url = r2_upload_video(video, profile, env)

    auth_headers = {"Authorization": f"Bearer {access_token}"}

    # 1. Create Reels container
    create_body = urllib.parse.urlencode(
        {
            "media_type": "REELS",
            "video_url": effective_url,
            "caption": caption,
            "share_to_feed": "true",
        }
    ).encode("utf-8")
    _, _, create_resp = http_json(
        "POST",
        f"{META_GRAPH_BASE}/{urllib.parse.quote(ig_user_id, safe='')}/media",
        headers={
            **auth_headers,
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data=create_body,
        timeout=60,
        env=env,
        extra_secrets=(access_token,),
    )
    creation_id = create_resp.get("id")
    if not creation_id:
        raise ShortpostError("Instagram media container creation did not return an ID.")

    # 2. Poll container status until FINISHED
    deadline = time.monotonic() + poll_timeout
    while True:
        _, _, status_resp = http_json(
            "GET",
            f"{META_GRAPH_BASE}/{urllib.parse.quote(str(creation_id), safe='')}?fields=status_code,status",
            headers=auth_headers,
            timeout=30,
            env=env,
            extra_secrets=(access_token,),
        )
        status_code = str(status_resp.get("status_code") or "").upper()
        if status_code in ("FINISHED", "PUBLISHED"):
            break
        if status_code in ("ERROR", "EXPIRED"):
            detail = status_resp.get("status") or status_code
            raise ShortpostError(
                f"Instagram Reel container {creation_id} failed ({status_code}): {detail}"
            )
        if time.monotonic() >= deadline:
            raise ShortpostError(
                f"Timed out waiting for Instagram Reel container {creation_id} "
                f"(last status: {status_code or 'unknown'})."
            )
        time.sleep(poll_interval)

    # 3. Publish container
    pub_body = urllib.parse.urlencode({"creation_id": str(creation_id)}).encode("utf-8")
    _, _, pub_resp = http_json(
        "POST",
        f"{META_GRAPH_BASE}/{urllib.parse.quote(ig_user_id, safe='')}/media_publish",
        headers={
            **auth_headers,
            "Content-Type": "application/x-www-form-urlencoded",
        },
        data=pub_body,
        timeout=60,
        env=env,
        extra_secrets=(access_token,),
    )
    media_id = str(pub_resp.get("id") or "")
    if not media_id:
        raise ShortpostError("Instagram media_publish did not return a published media ID.")

    # 4. Fetch permalink
    permalink = f"https://www.instagram.com/reel/{media_id}/"
    try:
        _, _, meta_resp = http_json(
            "GET",
            f"{META_GRAPH_BASE}/{urllib.parse.quote(media_id, safe='')}?fields=permalink,shortcode",
            headers=auth_headers,
            timeout=30,
            env=env,
            extra_secrets=(access_token,),
        )
        if meta_resp.get("permalink"):
            permalink = str(meta_resp["permalink"])
        elif meta_resp.get("shortcode"):
            permalink = f"https://www.instagram.com/reel/{meta_resp['shortcode']}/"
    except ShortpostError:
        pass

    # 5. Optional R2 cleanup
    if cleanup_r2 and uploaded_r2_key:
        ok, msg = r2_delete_object(uploaded_r2_key, env)
        cleanup_note = msg if ok else f"Warning: R2 cleanup failed ({msg})"

    return media_id, permalink, cleanup_note
