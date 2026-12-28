"""Optional Cloudflare R2 temporary object upload and cleanup for Instagram Reels.

Supports two zero-pip upload paths:
  1. Pure-stdlib AWS Signature Version 4 S3 PUT/DELETE when R2_ACCOUNT_ID,
     R2_ACCESS_KEY_ID, and R2_SECRET_ACCESS_KEY are set in the profile .env.
  2. Local `wrangler` (or `npx wrangler`) fallback when only R2_BUCKET and
     R2_PUBLIC_BASE_URL are configured.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, List, Optional, Tuple

from shortpost.config import ShortpostError, redact_secrets, utc_now
from shortpost.probe import VideoInfo

EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def resolve_wrangler_command() -> Optional[List[str]]:
    wrangler_bin = shutil.which("wrangler")
    if wrangler_bin:
        return [wrangler_bin]
    npx_bin = shutil.which("npx")
    if npx_bin:
        return [npx_bin, "--yes", "wrangler"]
    return None


def has_r2_sigv4_credentials(env: Dict[str, str]) -> bool:
    return bool(
        env.get("R2_ACCOUNT_ID", "").strip()
        and env.get("R2_ACCESS_KEY_ID", "").strip()
        and env.get("R2_SECRET_ACCESS_KEY", "").strip()
    )


def r2_build_object_key(
    video: VideoInfo,
    profile: str,
    env: Dict[str, str],
    now: Optional[dt.datetime] = None,
) -> str:
    prefix = env.get("R2_KEY_PREFIX", f"{profile}/reels").strip("/")
    safe_stem = re.sub(r"[^a-zA-Z0-9._-]+", "-", video.path.stem).strip("-") or "clip"
    ts = (now if now is not None else utc_now()).strftime("%Y%m%dT%H%M%SZ")
    if prefix:
        return f"{prefix}/{ts}_{video.sha256[:12]}_{safe_stem}.mp4"
    return f"{ts}_{video.sha256[:12]}_{safe_stem}.mp4"


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def r2_sigv4_headers(
    method: str,
    account_id: str,
    bucket: str,
    object_key: str,
    payload_sha256: str,
    access_key_id: str,
    secret_access_key: str,
    content_type: Optional[str] = None,
    now: Optional[dt.datetime] = None,
) -> Tuple[str, Dict[str, str]]:
    """Build endpoint URL and AWS SigV4 headers for Cloudflare R2 S3 API."""
    current = (now if now is not None else utc_now()).astimezone(dt.timezone.utc)
    amz_date = current.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = current.strftime("%Y%m%d")
    region = "auto"
    service = "s3"

    host = f"{account_id}.r2.cloudflarestorage.com"
    encoded_bucket = urllib.parse.quote(bucket, safe="")
    encoded_key = urllib.parse.quote(object_key.lstrip("/"), safe="/-_.~")
    canonical_uri = f"/{encoded_bucket}/{encoded_key}"
    endpoint_url = f"https://{host}{canonical_uri}"

    sign_headers: Dict[str, str] = {
        "host": host,
        "x-amz-content-sha256": payload_sha256,
        "x-amz-date": amz_date,
    }
    if content_type:
        sign_headers["content-type"] = content_type

    sorted_keys = sorted(sign_headers.keys())
    canonical_headers = "".join(f"{k}:{sign_headers[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)
    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            "",
            canonical_headers,
            signed_headers,
            payload_sha256,
        ]
    )

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    k_date = _hmac_sha256(f"AWS4{secret_access_key}".encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={access_key_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )

    request_headers: Dict[str, str] = {
        "Authorization": auth_header,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_sha256,
    }
    if content_type:
        request_headers["Content-Type"] = content_type
    return endpoint_url, request_headers


def _r2_s3_request(
    method: str,
    url: str,
    headers: Dict[str, str],
    data: Optional[bytes],
    env: Dict[str, str],
    timeout: int = 180,
) -> int:
    req = urllib.request.Request(url, data=data, method=method.upper())
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            body = exc.read()
        except Exception:
            pass
        snippet = redact_secrets(body.decode("utf-8", errors="replace")[:400], env=env)
        raise ShortpostError(f"Cloudflare R2 S3 {method.upper()} failed (HTTP {exc.code}): {snippet}") from exc
    except urllib.error.URLError as exc:
        reason = redact_secrets(str(exc.reason), env=env)
        raise ShortpostError(f"Cloudflare R2 network error on {method.upper()}: {reason}") from exc


def r2_upload_video(
    video: VideoInfo,
    profile: str,
    env: Dict[str, str],
) -> Tuple[str, str]:
    """Upload a local .mp4 to Cloudflare R2 and return (object_key, public_url)."""
    bucket = env.get("R2_BUCKET", "").strip()
    base_url = env.get("R2_PUBLIC_BASE_URL", "").strip().rstrip("/")
    if not bucket or not base_url:
        raise ShortpostError(
            "Instagram requires --video-url or R2_BUCKET + R2_PUBLIC_BASE_URL in your profile .env."
        )
    if not base_url.startswith("https://"):
        raise ShortpostError("R2_PUBLIC_BASE_URL must start with https://.")

    object_key = r2_build_object_key(video, profile, env)
    public_url = f"{base_url}/{urllib.parse.quote(object_key, safe='/')}"

    if has_r2_sigv4_credentials(env):
        endpoint_url, headers = r2_sigv4_headers(
            method="PUT",
            account_id=env["R2_ACCOUNT_ID"].strip(),
            bucket=bucket,
            object_key=object_key,
            payload_sha256=video.sha256,
            access_key_id=env["R2_ACCESS_KEY_ID"].strip(),
            secret_access_key=env["R2_SECRET_ACCESS_KEY"].strip(),
            content_type="video/mp4",
        )
        payload = video.path.read_bytes()
        headers["Content-Length"] = str(len(payload))
        _r2_s3_request("PUT", endpoint_url, headers=headers, data=payload, env=env)
        return object_key, public_url

    wrangler_cmd = resolve_wrangler_command()
    if not wrangler_cmd:
        raise ShortpostError(
            "Configure R2_ACCOUNT_ID + R2_ACCESS_KEY_ID + R2_SECRET_ACCESS_KEY for stdlib S3 uploads, "
            "install wrangler (npm i -g wrangler), or pass --video-url."
        )

    cmd = [
        *wrangler_cmd,
        "r2",
        "object",
        "put",
        f"{bucket}/{object_key}",
        "--file",
        str(video.path),
        "--content-type",
        "video/mp4",
        "--remote",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()[:400]
        raise ShortpostError(f"Cloudflare R2 upload failed: {redact_secrets(err, env=env)}")

    return object_key, public_url


def r2_delete_object(object_key: str, env: Dict[str, str]) -> Tuple[bool, str]:
    """Delete a temporary Cloudflare R2 object."""
    bucket = env.get("R2_BUCKET", "").strip()
    if not bucket:
        return False, "Missing R2_BUCKET."

    if has_r2_sigv4_credentials(env):
        try:
            endpoint_url, headers = r2_sigv4_headers(
                method="DELETE",
                account_id=env["R2_ACCOUNT_ID"].strip(),
                bucket=bucket,
                object_key=object_key,
                payload_sha256=EMPTY_SHA256,
                access_key_id=env["R2_ACCESS_KEY_ID"].strip(),
                secret_access_key=env["R2_SECRET_ACCESS_KEY"].strip(),
            )
            _r2_s3_request("DELETE", endpoint_url, headers=headers, data=None, env=env, timeout=60)
            return True, f"Deleted R2 object {bucket}/{object_key}"
        except ShortpostError as exc:
            return False, str(exc)

    wrangler_cmd = resolve_wrangler_command()
    if not wrangler_cmd:
        return False, "Missing R2 S3 keys and wrangler command."
    cmd = [
        *wrangler_cmd,
        "r2",
        "object",
        "delete",
        f"{bucket}/{object_key}",
        "--remote",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()[:300]
        return False, redact_secrets(err, env=env)
    return True, f"Deleted R2 object {bucket}/{object_key}"
