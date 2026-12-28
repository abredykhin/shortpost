"""24-hour SHA-256 duplicate-post guard and JSONL publish ledger."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from shortpost.config import format_iso_utc, parse_iso_datetime, utc_now
from shortpost.probe import VideoInfo

DUPLICATE_WINDOW_SECONDS = 24 * 3600


def read_ledger_entries(ledger_path: Path) -> List[Dict[str, Any]]:
    """Read all valid JSON objects from the append-only JSONL ledger."""
    if not ledger_path.exists():
        return []
    entries: List[Dict[str, Any]] = []
    for raw_line in ledger_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                entries.append(parsed)
        except json.JSONDecodeError:
            continue
    return entries


def find_recent_duplicate(
    ledger_path: Path,
    profile: str,
    platform: str,
    video_sha256: str,
    now: Optional[dt.datetime] = None,
    window_seconds: int = DUPLICATE_WINDOW_SECONDS,
) -> Optional[Dict[str, Any]]:
    """Return the most recent matching entry within the duplicate window, if any."""
    current = now if now is not None else utc_now()
    entries = read_ledger_entries(ledger_path)
    for entry in reversed(entries):
        if (
            entry.get("profile") == profile
            and entry.get("platform") == platform
            and entry.get("video_sha256") == video_sha256
        ):
            ts_str = entry.get("timestamp")
            if not isinstance(ts_str, str):
                continue
            try:
                posted_at = parse_iso_datetime(ts_str)
            except ValueError:
                continue
            delta = (current - posted_at).total_seconds()
            if 0 <= delta <= window_seconds:
                return entry
    return None


def append_ledger_entry(
    ledger_path: Path,
    profile: str,
    platform: str,
    video: VideoInfo,
    caption: str,
    post_id: str,
    url: str,
    now: Optional[dt.datetime] = None,
) -> Dict[str, Any]:
    """Append a published post record to `published.jsonl`."""
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    preview = " ".join(caption.split())[:120]
    record = {
        "timestamp": format_iso_utc(now if now is not None else utc_now()),
        "profile": profile,
        "platform": platform,
        "video_sha256": video.sha256,
        "video_file": video.path.name,
        "caption_preview": preview,
        "post_id": post_id,
        "url": url,
    }
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def filter_ledger_entries(
    ledger_path: Path,
    profile: Optional[str] = None,
    platform: Optional[str] = None,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """Return newest-first ledger entries filtered by optional profile and platform."""
    entries = read_ledger_entries(ledger_path)
    filtered = [
        e
        for e in entries
        if (profile is None or e.get("profile") == profile)
        and (platform is None or e.get("platform") == platform)
    ]
    filtered.reverse()
    if limit > 0:
        return filtered[:limit]
    return filtered
