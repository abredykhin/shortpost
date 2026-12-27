"""Caption validation, X t.co 280-char weighting, and pre-flight checks."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from shortpost.config import ShortpostError, parse_iso_datetime, utc_now
from shortpost.probe import VideoInfo, validate_video_for_platforms

X_MAX_WEIGHTED_CHARS = 280
X_TCO_URL_LENGTH = 23
YOUTUBE_MAX_TITLE_CHARS = 100
MAX_RECOMMENDED_HASHTAGS = 10

URL_RE = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
HASHTAG_RE = re.compile(r"(?:^|\s)(#[A-Za-z0-9_]+)")
URL_TRAILING_PUNCT = ".,;:!?)'\"]"


def find_urls(text: str) -> List[str]:
    found: List[str] = []
    for match in URL_RE.finditer(text):
        cleaned = match.group(0).rstrip(URL_TRAILING_PUNCT)
        if cleaned:
            found.append(cleaned)
    return found


def find_hashtags(text: str) -> List[str]:
    return [m.group(1) for m in HASHTAG_RE.finditer(text)]


def _x_char_weight(ch: str) -> int:
    cp = ord(ch)
    if (
        0x0000 <= cp <= 0x10FF
        or 0x2000 <= cp <= 0x200D
        or 0x2010 <= cp <= 0x201F
        or 0x2032 <= cp <= 0x2037
    ):
        return 1
    return 2


def x_weighted_length(text: str) -> int:
    """Compute X post character length with t.co 23-char URL normalization."""
    normalized = unicodedata.normalize("NFC", text)
    total = 0
    pos = 0
    for match in URL_RE.finditer(normalized):
        start, end = match.span()
        raw_url = match.group(0)
        trimmed_url = raw_url.rstrip(URL_TRAILING_PUNCT)
        trailing_count = len(raw_url) - len(trimmed_url)
        url_end = end - trailing_count

        segment = normalized[pos:start]
        total += sum(_x_char_weight(ch) for ch in segment)
        if trimmed_url:
            total += X_TCO_URL_LENGTH
        else:
            total += sum(_x_char_weight(ch) for ch in raw_url)
            url_end = end
        pos = url_end
    if pos < len(normalized):
        total += sum(_x_char_weight(ch) for ch in normalized[pos:])
    return total


def resolve_youtube_title(
    caption: str,
    explicit_title: Optional[str],
    video_path: Path,
    append_shorts_tag: bool,
) -> str:
    if explicit_title is not None and explicit_title.strip():
        title = explicit_title.strip()
    else:
        first_line = ""
        for line in caption.splitlines():
            stripped = line.strip()
            if stripped:
                first_line = stripped
                break
        if not first_line:
            first_line = video_path.stem.replace("-", " ").replace("_", " ").strip()
        if len(first_line) > YOUTUBE_MAX_TITLE_CHARS:
            title = first_line[: YOUTUBE_MAX_TITLE_CHARS - 3].rstrip() + "..."
        else:
            title = first_line

    if append_shorts_tag and "#shorts" not in title.lower():
        suffix = " #Shorts"
        if len(title) + len(suffix) <= YOUTUBE_MAX_TITLE_CHARS:
            title = title + suffix
        else:
            raise ShortpostError(
                f"YouTube title with '{suffix}' exceeds {YOUTUBE_MAX_TITLE_CHARS} chars "
                f"({len(title) + len(suffix)} chars). Shorten --title."
            )
    return title


@dataclass
class ValidationReport:
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "notes": list(self.notes),
        }


def validate_caption(
    caption: str,
    platforms: Sequence[str],
    youtube_title: Optional[str] = None,
) -> ValidationReport:
    """Validate caption length, YouTube title, URLs, hashtags, whitespace, and punctuation."""
    report = ValidationReport()

    if not caption or not caption.strip():
        report.errors.append("Caption cannot be empty.")
        return report

    if "\u2014" in caption:
        report.warnings.append(
            "Caption contains an em dash (U+2014). Replace with a comma, period, colon, or hyphen."
        )
    if youtube_title and "\u2014" in youtube_title:
        report.warnings.append(
            "YouTube title contains an em dash (U+2014). Replace with a comma, period, colon, or hyphen."
        )

    if "\n\n\n" in caption:
        report.warnings.append("Caption contains 3+ consecutive blank lines; tighten spacing.")

    hashtags = find_hashtags(caption)
    if len(hashtags) > MAX_RECOMMENDED_HASHTAGS:
        report.warnings.append(
            f"Caption contains {len(hashtags)} hashtags (recommended <= {MAX_RECOMMENDED_HASHTAGS})."
        )

    urls_in_caption = find_urls(caption)
    if urls_in_caption:
        if "instagram" in platforms:
            report.warnings.append(
                "Instagram Reels captions do not make raw URLs clickable. Consider removing the URL or pointing to bio."
            )
        if "youtube" in platforms:
            report.warnings.append(
                "YouTube Shorts descriptions do not make raw URLs clickable for most viewers. Consider removing the URL."
            )

    if "x" in platforms:
        x_len = x_weighted_length(caption)
        if x_len > X_MAX_WEIGHTED_CHARS:
            report.errors.append(
                f"X caption exceeds {X_MAX_WEIGHTED_CHARS} chars ({x_len} chars with 23-char t.co URL weighting)."
            )

    if "youtube" in platforms and youtube_title is not None:
        if len(youtube_title) > YOUTUBE_MAX_TITLE_CHARS:
            report.errors.append(
                f"YouTube title exceeds {YOUTUBE_MAX_TITLE_CHARS} chars ({len(youtube_title)} chars)."
            )
        if not youtube_title.strip():
            report.errors.append("YouTube title cannot be empty.")

    return report


def validate_publish_preflight(
    video: VideoInfo,
    platforms: Sequence[str],
    caption: str,
    youtube_title: Optional[str] = None,
    video_url: Optional[str] = None,
    publish_at: Optional[str] = None,
) -> ValidationReport:
    """Run all offline video, caption, URL, and schedule guardrails."""
    report = ValidationReport()

    vid_errors, vid_warnings, vid_notes = validate_video_for_platforms(video, platforms)
    report.errors.extend(vid_errors)
    report.warnings.extend(vid_warnings)
    report.notes.extend(vid_notes)

    cap_report = validate_caption(caption, platforms, youtube_title=youtube_title)
    report.errors.extend(cap_report.errors)
    report.warnings.extend(cap_report.warnings)
    report.notes.extend(cap_report.notes)

    if video_url is not None and not video_url.startswith("https://"):
        report.errors.append("--video-url must start with https://.")

    if publish_at is not None:
        try:
            scheduled = parse_iso_datetime(publish_at)
            if scheduled <= utc_now():
                report.warnings.append("--publish-at timestamp is in the past.")
        except ValueError as exc:
            report.errors.append(f"Invalid --publish-at ISO8601 timestamp '{publish_at}': {exc}")
        non_yt = [p for p in platforms if p != "youtube"]
        if non_yt:
            report.warnings.append(
                f"--publish-at is only applied to YouTube; {', '.join(non_yt)} will publish immediately."
            )

    return report
