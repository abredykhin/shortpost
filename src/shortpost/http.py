"""Pure-stdlib HTTP helpers, chunk math, and multipart/form-data encoding."""

from __future__ import annotations

import json
import secrets
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Sequence, Tuple

from shortpost.config import ShortpostError, redact_secrets


def compute_chunk_ranges(total_bytes: int, chunk_size: int) -> List[Tuple[int, int, int]]:
    """Return list of (segment_index, start_offset, byte_length) covering total_bytes."""
    if total_bytes <= 0:
        raise ValueError("total_bytes must be > 0")
    if chunk_size <= 0:
        raise ValueError("chunk_size must be > 0")
    ranges: List[Tuple[int, int, int]] = []
    offset = 0
    idx = 0
    while offset < total_bytes:
        length = min(chunk_size, total_bytes - offset)
        ranges.append((idx, offset, length))
        offset += length
        idx += 1
    return ranges


def encode_multipart_form_data(
    fields: Sequence[Tuple[str, str]],
    files: Sequence[Tuple[str, str, bytes, str]],
    boundary: Optional[str] = None,
) -> Tuple[str, bytes]:
    """Build a multipart/form-data payload using Python stdlib only."""
    b = boundary if boundary is not None else f"----ShortpostBoundary{secrets.token_hex(12)}"
    parts: List[bytes] = []
    for name, value in fields:
        parts.append(f"--{b}\r\n".encode("ascii"))
        parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        parts.append(str(value).encode("utf-8"))
        parts.append(b"\r\n")
    for name, filename, content, content_type in files:
        parts.append(f"--{b}\r\n".encode("ascii"))
        parts.append(
            f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode(
                "utf-8"
            )
        )
        parts.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        parts.append(content)
        parts.append(b"\r\n")
    parts.append(f"--{b}--\r\n".encode("ascii"))
    return f"multipart/form-data; boundary={b}", b"".join(parts)


def http_request(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    data: Optional[bytes] = None,
    timeout: int = 60,
    env: Optional[Dict[str, str]] = None,
    extra_secrets: Sequence[str] = (),
    allow_statuses: Sequence[int] = (),
) -> Tuple[int, Dict[str, str], bytes]:
    """Perform an HTTP request with secret redaction on error."""
    req = urllib.request.Request(url, data=data, method=method.upper())
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), resp_headers, resp.read()
    except urllib.error.HTTPError as exc:
        body_bytes = b""
        try:
            body_bytes = exc.read()
        except Exception:
            pass
        finally:
            try:
                exc.close()
            except Exception:
                pass
        if exc.code in allow_statuses:
            resp_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            return int(exc.code), resp_headers, body_bytes
        snippet = body_bytes.decode("utf-8", errors="replace")[:500]
        safe_snippet = redact_secrets(snippet, env=env, extra=extra_secrets)
        safe_url = redact_secrets(url.split("?", 1)[0], env=env, extra=extra_secrets)
        raise ShortpostError(
            f"HTTP {exc.code} on {method.upper()} {safe_url}: {safe_snippet}"
        ) from exc
    except urllib.error.URLError as exc:
        safe_reason = redact_secrets(str(exc.reason), env=env, extra=extra_secrets)
        raise ShortpostError(
            f"Network error on {method.upper()} {url.split('?', 1)[0]}: {safe_reason}"
        ) from exc


def http_json(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    data: Optional[bytes] = None,
    timeout: int = 60,
    env: Optional[Dict[str, str]] = None,
    extra_secrets: Sequence[str] = (),
) -> Tuple[int, Dict[str, str], Dict[str, Any]]:
    """Perform an HTTP request and decode a JSON response object."""
    status, resp_headers, raw = http_request(
        method=method,
        url=url,
        headers=headers,
        data=data,
        timeout=timeout,
        env=env,
        extra_secrets=extra_secrets,
    )
    if not raw.strip():
        return status, resp_headers, {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise ShortpostError(f"Expected JSON response from {url.split('?', 1)[0]}: {exc}") from exc
    return status, resp_headers, parsed
