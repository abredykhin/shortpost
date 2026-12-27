"""Video inspection via ffprobe, SHA-256 hashing, and platform media checks."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from shortpost.config import ShortpostError

VALID_VIDEO_CODECS = frozenset({"h264", "hevc"})
VALID_CONTAINERS = frozenset({"mp4", "mov", "m4v", "3gp", "isom", "mp42"})
DURATION_WARN_LIMITS: Dict[str, float] = {
    "youtube": 60.0,
    "instagram": 90.0,
    "x": 140.0,
}


@dataclass
class VideoInfo:
    path: Path
    size_bytes: int
    sha256: str
    codec_name: str
    width: int
    height: int
    duration_seconds: float
    audio_codec: Optional[str] = None
    container_format: Optional[str] = None

    @property
    def aspect_ratio(self) -> float:
        return self.width / self.height if self.height > 0 else 0.0

    @property
    def aspect_label(self) -> str:
        if self.width <= 0 or self.height <= 0:
            return "unknown"
        r = self.aspect_ratio
        if abs(r - (9 / 16)) < 0.04:
            return "9:16"
        if abs(r - (16 / 9)) < 0.04:
            return "16:9"
        if abs(r - 1.0) < 0.04:
            return "1:1"
        if abs(r - (4 / 5)) < 0.04:
            return "4:5"
        if abs(r - (4 / 3)) < 0.04:
            return "4:3"
        return f"{self.width}:{self.height} ({r:.2f})"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": str(self.path),
            "filename": self.path.name,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "codec_name": self.codec_name,
            "width": self.width,
            "height": self.height,
            "aspect_label": self.aspect_label,
            "duration_seconds": round(self.duration_seconds, 3),
            "audio_codec": self.audio_codec,
            "container_format": self.container_format,
        }


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def extract_display_dimensions(stream: Dict[str, Any]) -> Tuple[int, int]:
    """Return display (width, height), honoring 90/270 rotation metadata."""
    width = int(stream.get("width") or 0)
    height = int(stream.get("height") or 0)
    rotation = 0
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        try:
            rotation = int(float(tags["rotate"]))
        except (TypeError, ValueError):
            rotation = 0
    for side_data in stream.get("side_data_list") or []:
        if "rotation" in side_data:
            try:
                rotation = int(float(side_data["rotation"]))
                break
            except (TypeError, ValueError):
                pass
    if abs(rotation) % 180 == 90:
        return height, width
    return width, height


def parse_ffprobe_output(
    raw_json: str, path: Path, size_bytes: int, sha256: str
) -> VideoInfo:
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise ShortpostError(f"Failed to parse ffprobe output for {path}: {exc}") from exc

    streams = data.get("streams") or []
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not video_stream:
        raise ShortpostError(f"No video stream found in {path}.")

    codec = str(video_stream.get("codec_name") or "").lower()
    width, height = extract_display_dimensions(video_stream)
    fmt = data.get("format") or {}
    container_raw = str(fmt.get("format_name") or "").lower() or None
    dur_raw = video_stream.get("duration") or fmt.get("duration") or 0
    try:
        duration = float(dur_raw)
    except (TypeError, ValueError):
        duration = 0.0

    audio_codec = str(audio_stream.get("codec_name") or "").lower() if audio_stream else None
    return VideoInfo(
        path=path,
        size_bytes=size_bytes,
        sha256=sha256,
        codec_name=codec,
        width=width,
        height=height,
        duration_seconds=duration,
        audio_codec=audio_codec,
        container_format=container_raw,
    )


def probe_video(path: Path) -> VideoInfo:
    if not path.exists() or not path.is_file():
        raise ShortpostError(f"Video file not found: {path}")
    size_bytes = path.stat().st_size
    if size_bytes <= 0:
        raise ShortpostError(f"Video file is empty: {path}")

    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        raise ShortpostError(
            "ffprobe not found in PATH. Install ffmpeg (for example: brew install ffmpeg)."
        )

    proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        err = proc.stderr.strip() or "unknown ffprobe error"
        raise ShortpostError(f"ffprobe failed on {path}: {err}")

    sha256 = compute_sha256(path)
    return parse_ffprobe_output(proc.stdout, path, size_bytes, sha256)


def validate_video_for_platforms(
    video: VideoInfo, platforms: Sequence[str]
) -> Tuple[List[str], List[str], List[str]]:
    """Validate video codec, container, aspect ratio, and duration per platform."""
    errors: List[str] = []
    warnings: List[str] = []
    notes: List[str] = []

    if video.container_format:
        tokens = {t.strip() for t in video.container_format.split(",") if t.strip()}
        if tokens and not (tokens & VALID_CONTAINERS):
            warnings.append(
                f"Container format '{video.container_format}' is not MP4/MOV; remux to .mp4 for best compatibility."
            )

    if video.codec_name not in VALID_VIDEO_CODECS:
        errors.append(
            f"Unsupported video codec '{video.codec_name}'. Re-encode to H.264 (h264) or HEVC (hevc)."
        )
    if video.width <= 0 or video.height <= 0:
        errors.append("Video has invalid dimensions (width or height is 0).")
    if video.duration_seconds <= 0:
        errors.append("Video has invalid duration (0s).")

    ratio = video.aspect_ratio
    for platform in platforms:
        limit = DURATION_WARN_LIMITS[platform]
        if video.duration_seconds > limit:
            warnings.append(
                f"{platform}: duration {video.duration_seconds:.1f}s exceeds recommended {limit:.0f}s limit."
            )
        if platform in ("instagram", "youtube"):
            if video.width >= video.height:
                warnings.append(
                    f"{platform}: video is {video.aspect_label} ({video.width}x{video.height}); "
                    f"vertical 9:16 is expected for {'Reels' if platform == 'instagram' else 'Shorts'}."
                )
            elif abs(ratio - (9 / 16)) > 0.08:
                warnings.append(
                    f"{platform}: aspect ratio {video.aspect_label} ({video.width}x{video.height}) "
                    "differs from standard 9:16."
                )
        elif platform == "x":
            if video.height > video.width:
                warnings.append(
                    f"x: video is portrait {video.aspect_label} ({video.width}x{video.height}); "
                    "16:9 or 1:1 displays better in the X timeline without vertical cropping."
                )
            elif ratio < (1 / 3) or ratio > 3.0:
                warnings.append(
                    f"x: extreme aspect ratio {video.aspect_label} may be rejected by X media upload."
                )

    if "youtube" in platforms and video.duration_seconds <= 60.0 and video.height >= video.width:
        notes.append(
            f"youtube: duration is {video.duration_seconds:.1f}s (<= 60s) and vertical/square, "
            "so YouTube automatically classifies it as a Short."
        )

    return errors, warnings, notes
