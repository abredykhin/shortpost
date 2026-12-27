"""Command-line interface for shortpost."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from shortpost import __version__
from shortpost.caption import (
    YOUTUBE_MAX_TITLE_CHARS,
    X_MAX_WEIGHTED_CHARS,
    resolve_youtube_title,
    validate_publish_preflight,
    x_weighted_length,
)
from shortpost.config import (
    DEFAULT_PROFILE,
    ShortpostError,
    check_platform_credentials,
    check_secret_file_permissions,
    format_iso_utc,
    get_profile_env_path,
    get_youtube_token_path,
    parse_env_file,
    parse_iso_datetime,
    parse_platforms,
    utc_now,
    validate_profile_name,
)
from shortpost.probe import probe_video


def load_caption(args: argparse.Namespace) -> str:
    if args.caption_file:
        p = Path(args.caption_file).expanduser()
        if not p.exists() or not p.is_file():
            raise ShortpostError(f"Caption file not found: {p}")
        return p.read_text(encoding="utf-8").strip()
    return (args.caption or "").strip()


def cmd_validate(args: argparse.Namespace) -> int:
    platforms = parse_platforms(args.platforms)
    caption = load_caption(args)
    if not caption:
        raise ShortpostError("Caption cannot be empty.")

    video_path = Path(args.video).expanduser().resolve()
    video = probe_video(video_path)

    yt_title: Optional[str] = None
    if "youtube" in platforms:
        yt_title = resolve_youtube_title(
            caption=caption,
            explicit_title=args.title,
            video_path=video.path,
            append_shorts_tag=bool(args.append_shorts_tag),
        )

    report = validate_publish_preflight(
        video=video,
        platforms=platforms,
        caption=caption,
        youtube_title=yt_title,
        video_url=args.video_url,
        publish_at=args.publish_at,
    )

    payload: Dict[str, Any] = {
        "ok": report.ok,
        "platforms": platforms,
        "video": video.to_dict(),
        "youtube_title": yt_title,
        "x_weighted_length": x_weighted_length(caption) if "x" in platforms else None,
        "errors": report.errors,
        "warnings": report.warnings,
        "notes": report.notes,
    }

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0 if report.ok else 1

    print("=== VALIDATION REPORT ===")
    print(f"Platforms: {', '.join(platforms)}")
    print(
        f"Video:     {video.path.name} ({video.size_bytes / (1024 * 1024):.2f} MB, "
        f"{video.codec_name}, {video.width}x{video.height} [{video.aspect_label}], "
        f"{video.duration_seconds:.2f}s, sha256={video.sha256[:12]})"
    )
    if yt_title is not None:
        print(f"YT Title:  {yt_title} ({len(yt_title)}/{YOUTUBE_MAX_TITLE_CHARS} chars)")
    if "x" in platforms:
        print(f"X Length:  {x_weighted_length(caption)}/{X_MAX_WEIGHTED_CHARS} weighted chars")

    if report.notes:
        print("\nNotes:")
        for note in report.notes:
            print(f"  - {note}")
    if report.warnings:
        print("\nWarnings:")
        for warn in report.warnings:
            print(f"  - {warn}")
    if report.errors:
        print("\nErrors (blocking):")
        for err in report.errors:
            print(f"  - {err}")
        return 1

    print("\nValidation passed.")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    profile = validate_profile_name(args.profile)
    env_path = get_profile_env_path(profile)
    token_path = get_youtube_token_path(profile)
    env = parse_env_file(env_path)
    now = utc_now()

    perm_warnings: List[str] = []
    for candidate in (env_path, token_path):
        warn = check_secret_file_permissions(candidate)
        if warn:
            perm_warnings.append(warn)

    ffprobe_bin = shutil.which("ffprobe")

    ig_missing = [k for k in ("IG_USER_ID", "IG_ACCESS_TOKEN") if not env.get(k)]
    ig_expiry_info: Optional[str] = None
    if env.get("IG_TOKEN_EXPIRES_AT"):
        try:
            exp = parse_iso_datetime(env["IG_TOKEN_EXPIRES_AT"])
            days_left = (exp - now).total_seconds() / 86400.0
            state = f"{days_left:.1f} days remaining" if days_left > 0 else "EXPIRED"
            ig_expiry_info = f"{format_iso_utc(exp)} ({state})"
        except ValueError:
            ig_expiry_info = f"unparseable ({env['IG_TOKEN_EXPIRES_AT']})"

    yt_missing = check_platform_credentials("youtube", env, token_path)
    x_missing = check_platform_credentials("x", env, token_path)

    payload: Dict[str, Any] = {
        "profile": profile,
        "config_path": str(env_path),
        "config_exists": env_path.exists(),
        "permission_warnings": perm_warnings,
        "tools": {
            "ffprobe": bool(ffprobe_bin),
        },
        "platforms": {
            "instagram": {
                "configured": not ig_missing,
                "missing": ig_missing,
                "ig_user_id": env.get("IG_USER_ID") or None,
                "token_expiry": ig_expiry_info,
            },
            "youtube": {
                "configured": not yt_missing,
                "missing": yt_missing,
                "token_file": str(token_path),
                "token_exists": token_path.exists(),
            },
            "x": {
                "configured": not x_missing,
                "missing": x_missing,
            },
        },
    }

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print(f"Profile: {profile}")
    print(f"Config env: {env_path} ({'present' if env_path.exists() else 'missing'})")
    for warn in perm_warnings:
        print(f"  WARNING: {warn}")
    print(f"Tools: ffprobe={'ok' if ffprobe_bin else 'MISSING'}")
    print("")

    ig_status = "configured" if not ig_missing else f"incomplete (missing: {', '.join(ig_missing)})"
    print(f"Instagram Reels: {ig_status}")
    if env.get("IG_USER_ID"):
        print(f"  IG_USER_ID: {env['IG_USER_ID']}")
    if ig_expiry_info:
        print(f"  Token expiry: {ig_expiry_info}")

    yt_status = "configured" if not yt_missing else f"incomplete (missing: {', '.join(yt_missing)})"
    print(f"YouTube Shorts: {yt_status}")

    x_status = "configured" if not x_missing else f"incomplete (missing: {', '.join(x_missing)})"
    print(f"X (Twitter): {x_status}")

    if not env_path.exists():
        print("")
        print(f"Next step: create {env_path} (chmod 600) with your API credentials.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shortpost",
        description="Zero-dependency direct-API video publisher for Instagram Reels, YouTube Shorts, and X.",
    )
    parser.add_argument("--version", action="version", version=f"shortpost {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # doctor
    p_doc = sub.add_parser("doctor", help="Check credentials, permissions, and local tools for a profile.")
    p_doc.add_argument("--profile", default=DEFAULT_PROFILE, help="Profile name (default: default).")
    p_doc.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_doc.set_defaults(func=cmd_doctor)

    # validate
    p_val = sub.add_parser("validate", help="Run offline ffprobe and caption checks on a video.")
    p_val.add_argument("--profile", default=DEFAULT_PROFILE, help="Profile name (default: default).")
    p_val.add_argument("--platforms", required=True, help="Comma-separated targets: instagram,youtube,x.")
    p_val.add_argument("--video", required=True, help="Path to local .mp4 video file.")
    cap_group = p_val.add_mutually_exclusive_group(required=True)
    cap_group.add_argument("--caption-file", help="Path to UTF-8 file containing caption text.")
    cap_group.add_argument("--caption", help="Inline caption text.")
    p_val.add_argument("--title", help="YouTube title (<= 100 chars; defaults to first line of caption).")
    p_val.add_argument("--publish-at", help="Optional ISO8601 schedule timestamp for YouTube.")
    p_val.add_argument("--append-shorts-tag", action="store_true", help="Append ' #Shorts' to YouTube title.")
    p_val.add_argument("--video-url", help="Public HTTPS video URL for Instagram Reels.")
    p_val.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_val.set_defaults(func=cmd_validate)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ShortpostError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1
