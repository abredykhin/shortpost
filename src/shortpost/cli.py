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
    SUPPORTED_PLATFORMS,
    ShortpostError,
    check_platform_credentials,
    check_secret_file_permissions,
    format_iso_utc,
    get_ledger_path,
    get_profile_env_path,
    get_youtube_token_path,
    parse_env_file,
    parse_iso_datetime,
    parse_platforms,
    redact_secrets,
    upsert_env_values,
    utc_now,
    validate_profile_name,
)
from shortpost.http import compute_chunk_ranges
from shortpost.instagram import (
    exchange_instagram_token,
    inspect_instagram_token_status,
    publish_instagram_reel,
)
from shortpost.ledger import (
    append_ledger_entry,
    filter_ledger_entries,
    find_recent_duplicate,
    read_ledger_entries,
)
from shortpost.probe import probe_video
from shortpost.r2 import has_r2_sigv4_credentials, resolve_wrangler_command
from shortpost.x import X_CHUNK_SIZE, publish_x_video
from shortpost.youtube import publish_youtube_short, run_youtube_oauth_loopback


def load_caption(args: argparse.Namespace) -> str:
    if args.caption_file:
        p = Path(args.caption_file).expanduser()
        if not p.exists() or not p.is_file():
            raise ShortpostError(f"Caption file not found: {p}")
        return p.read_text(encoding="utf-8").strip()
    return (args.caption or "").strip()


def cmd_validate(args: argparse.Namespace) -> int:
    profile = validate_profile_name(args.profile)
    platforms = parse_platforms(args.platforms)
    caption = load_caption(args)
    if not caption:
        raise ShortpostError("Caption cannot be empty.")

    video_path = Path(args.video).expanduser().resolve()
    video = probe_video(video_path)
    ledger_path = get_ledger_path()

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

    for platform in platforms:
        dup = find_recent_duplicate(ledger_path, profile, platform, video.sha256)
        if dup and not args.force:
            report.errors.append(
                f"{platform}: duplicate video (sha256 {video.sha256[:12]}) already published "
                f"for profile '{profile}' at {dup.get('timestamp')} ({dup.get('url')}). "
                "Pass --force to override."
            )

    payload: Dict[str, Any] = {
        "ok": report.ok,
        "profile": profile,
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
    print(f"Profile:   {profile}")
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


def cmd_history(args: argparse.Namespace) -> int:
    profile = validate_profile_name(args.profile) if args.profile else None
    platform = args.platform.strip().lower() if args.platform else None
    if platform and platform not in SUPPORTED_PLATFORMS:
        raise ShortpostError(
            f"Unsupported platform '{platform}'. Choose from: {', '.join(SUPPORTED_PLATFORMS)}."
        )
    ledger_path = get_ledger_path()
    entries = filter_ledger_entries(
        ledger_path=ledger_path,
        profile=profile,
        platform=platform,
        limit=args.limit,
    )

    if args.json:
        print(
            json.dumps(
                {
                    "ok": True,
                    "ledger_path": str(ledger_path),
                    "count": len(entries),
                    "entries": entries,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    if not entries:
        print(f"No recorded posts in {ledger_path}.")
        return 0

    print(f"Publish history ({len(entries)} item(s) from {ledger_path}):")
    for entry in entries:
        ts = entry.get("timestamp", "unknown")
        prof = entry.get("profile", "unknown")
        plat = entry.get("platform", "unknown")
        vid = entry.get("video_file", "unknown")
        sha = str(entry.get("video_sha256", ""))[:12]
        url = entry.get("url", "")
        print(f"  - {ts} [{prof}/{plat}] {vid} (sha256={sha}) -> {url}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    profile = validate_profile_name(args.profile)
    env_path = get_profile_env_path(profile)
    token_path = get_youtube_token_path(profile)
    ledger_path = get_ledger_path()
    env = parse_env_file(env_path)
    now = utc_now()

    perm_warnings: List[str] = []
    for candidate in (env_path, token_path):
        warn = check_secret_file_permissions(candidate)
        if warn:
            perm_warnings.append(warn)

    ffprobe_bin = shutil.which("ffprobe")
    wrangler_cmd = resolve_wrangler_command()
    r2_sigv4 = has_r2_sigv4_credentials(env)
    r2_bucket = env.get("R2_BUCKET", "").strip()
    r2_base = env.get("R2_PUBLIC_BASE_URL", "").strip()
    if r2_sigv4:
        r2_mode = "stdlib-sigv4"
    elif wrangler_cmd:
        r2_mode = " ".join(wrangler_cmd)
    else:
        r2_mode = "none"

    ig_info = inspect_instagram_token_status(env, now=now)
    yt_missing = check_platform_credentials("youtube", env, token_path)
    yt_token_detail: Optional[str] = None
    if token_path.exists():
        try:
            tok = json.loads(token_path.read_text(encoding="utf-8"))
            has_refresh = bool(tok.get("refresh_token"))
            exp_raw = tok.get("expires_at")
            exp_note = "unknown"
            if isinstance(exp_raw, str):
                try:
                    exp_dt = parse_iso_datetime(exp_raw)
                    mins = (exp_dt - now).total_seconds() / 60.0
                    exp_note = (
                        f"{format_iso_utc(exp_dt)} ({mins:.0f}m remaining)"
                        if mins > 0
                        else f"{format_iso_utc(exp_dt)} (expired; will auto-refresh)"
                    )
                except ValueError:
                    exp_note = "unparseable"
            yt_token_detail = (
                f"refresh_token={'present' if has_refresh else 'missing'}, access_expiry={exp_note}"
            )
        except json.JSONDecodeError:
            yt_token_detail = "invalid JSON"

    x_missing = check_platform_credentials("x", env, token_path)
    profile_entries = [e for e in read_ledger_entries(ledger_path) if e.get("profile") == profile]

    payload: Dict[str, Any] = {
        "profile": profile,
        "config_path": str(env_path),
        "config_exists": env_path.exists(),
        "permission_warnings": perm_warnings,
        "tools": {
            "ffprobe": bool(ffprobe_bin),
            "r2_uploader": r2_mode,
        },
        "r2": {
            "configured": bool(r2_bucket and r2_base),
            "bucket": r2_bucket or None,
            "public_base_url": r2_base or None,
            "transport": r2_mode,
        },
        "platforms": {
            "instagram": ig_info,
            "youtube": {
                "configured": not yt_missing,
                "missing": yt_missing,
                "token_file": str(token_path),
                "token_exists": token_path.exists(),
                "token_detail": yt_token_detail,
            },
            "x": {
                "configured": not x_missing,
                "missing": x_missing,
            },
        },
        "ledger": {
            "path": str(ledger_path),
            "profile_post_count": len(profile_entries),
        },
    }

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print(f"Profile: {profile}")
    print(f"Config env: {env_path} ({'present' if env_path.exists() else 'missing'})")
    for warn in perm_warnings:
        print(f"  WARNING: {warn}")
    print(f"Tools: ffprobe={'ok' if ffprobe_bin else 'MISSING'}, r2_uploader={r2_mode}")
    print("")

    ig_status = (
        "configured"
        if ig_info["configured"]
        else f"incomplete (missing: {', '.join(ig_info['missing'])})"
    )
    print(f"Instagram Reels: {ig_status}")
    if ig_info["ig_user_id"]:
        print(f"  IG_USER_ID: {ig_info['ig_user_id']}")
    if ig_info["token_expiry"]:
        print(f"  Token expiry: {ig_info['token_expiry']}")

    if r2_bucket and r2_base:
        print(f"Cloudflare R2 temp hosting: configured (bucket={r2_bucket}, transport={r2_mode})")
    else:
        print("Cloudflare R2 temp hosting: not configured (optional; pass --video-url or set R2_BUCKET + R2_PUBLIC_BASE_URL)")

    yt_status = "configured" if not yt_missing else f"incomplete (missing: {', '.join(yt_missing)})"
    print(f"YouTube Shorts: {yt_status}")
    if yt_token_detail:
        print(f"  Token file: {token_path} ({yt_token_detail})")

    x_status = "configured" if not x_missing else f"incomplete (missing: {', '.join(x_missing)})"
    print(f"X (Twitter): {x_status}")

    print("")
    print(f"Publish ledger: {ledger_path} ({len(profile_entries)} recorded post(s) for '{profile}')")

    if not env_path.exists():
        print("")
        print(f"Next step: create {env_path} (chmod 600) with your API credentials.")
    return 0


def cmd_auth_youtube(args: argparse.Namespace) -> int:
    profile = validate_profile_name(args.profile)
    env_path = get_profile_env_path(profile)
    token_path = get_youtube_token_path(profile)
    env = parse_env_file(env_path)

    perm_warn = check_secret_file_permissions(env_path)
    if perm_warn:
        print(f"WARNING: {perm_warn}", file=sys.stderr)

    saved_obj = run_youtube_oauth_loopback(
        profile=profile,
        env=env,
        token_path=token_path,
        port=int(args.port),
        open_browser=not bool(args.no_browser),
    )
    print(f"Saved YouTube OAuth token to {token_path} (mode 0600).")
    print(
        "Refresh token: "
        + (
            "present"
            if saved_obj.get("refresh_token")
            else "MISSING (revoke app access and re-run with prompt=consent)"
        )
    )
    print(f"Access token expires at: {saved_obj['expires_at']}")
    return 0


def cmd_auth_instagram(args: argparse.Namespace) -> int:
    profile = validate_profile_name(args.profile)
    env_path = get_profile_env_path(profile)
    env = parse_env_file(env_path)

    perm_warn = check_secret_file_permissions(env_path)
    if perm_warn:
        print(f"WARNING: {perm_warn}", file=sys.stderr)

    long_token, expires_at, discovered = exchange_instagram_token(args.short_token, env)
    print(f"Exchanged 60-day Meta token (expires {expires_at}).")
    print("")
    if not discovered:
        print("No linked Instagram Business Accounts returned for this token.")
    else:
        print("Discovered linked Instagram Business Accounts:")
        for item in discovered:
            print(
                f"  - Page: {item['page_name']} (ID: {item['page_id']}) -> "
                f"IG @{item['ig_user']} (IG_USER_ID: {item['ig_id']})"
            )

    chosen_ig_id = discovered[0]["ig_id"] if discovered else "<YOUR_IG_USER_ID>"
    if args.save:
        updates = {
            "IG_ACCESS_TOKEN": long_token,
            "IG_TOKEN_EXPIRES_AT": expires_at,
        }
        if discovered:
            updates["IG_USER_ID"] = chosen_ig_id
        upsert_env_values(env_path, updates)
        print("")
        print(f"Saved Instagram credentials directly to {env_path} (mode 0600).")
    else:
        print("")
        print(f"Add these lines to {env_path} (then run: chmod 600 {env_path}):")
        print(f"IG_USER_ID={chosen_ig_id}")
        print(f"IG_ACCESS_TOKEN={long_token}")
        print(f"IG_TOKEN_EXPIRES_AT={expires_at}")
    return 0


def cmd_publish(args: argparse.Namespace) -> int:
    profile = validate_profile_name(args.profile)
    platforms = parse_platforms(args.platforms)
    caption = load_caption(args)
    if not caption:
        raise ShortpostError("Caption cannot be empty.")

    video_path = Path(args.video).expanduser().resolve()
    video = probe_video(video_path)

    env_path = get_profile_env_path(profile)
    token_path = get_youtube_token_path(profile)
    ledger_path = get_ledger_path()
    env = parse_env_file(env_path)

    perm_warn = check_secret_file_permissions(env_path)
    if perm_warn and not args.json:
        print(f"WARNING: {perm_warn}", file=sys.stderr)

    yt_title: Optional[str] = None
    yt_tags: List[str] = []
    if "youtube" in platforms:
        yt_title = resolve_youtube_title(
            caption=caption,
            explicit_title=args.title,
            video_path=video.path,
            append_shorts_tag=bool(args.append_shorts_tag),
        )
        if args.tags:
            yt_tags = [t.strip() for t in args.tags.split(",") if t.strip()]

    report = validate_publish_preflight(
        video=video,
        platforms=platforms,
        caption=caption,
        youtube_title=yt_title,
        video_url=args.video_url,
        publish_at=args.publish_at,
    )

    for platform in platforms:
        dup = find_recent_duplicate(ledger_path, profile, platform, video.sha256)
        if dup and not args.force:
            report.errors.append(
                f"{platform}: duplicate video (sha256 {video.sha256[:12]}) already published "
                f"for profile '{profile}' at {dup.get('timestamp')} ({dup.get('url')}). "
                "Pass --force to override."
            )

    live_mode = bool(args.confirm_publish) and not bool(args.dry_run)

    cred_missing: Dict[str, List[str]] = {}
    for platform in platforms:
        missing = check_platform_credentials(platform, env, token_path, video_url=args.video_url)
        if missing:
            cred_missing[platform] = missing
            if live_mode:
                report.errors.append(f"{platform}: missing credentials ({', '.join(missing)}).")

    if not live_mode or report.errors:
        payload: Dict[str, Any] = {
            "mode": "live" if live_mode else "dry_run",
            "ok": report.ok,
            "profile": profile,
            "platforms": platforms,
            "video": video.to_dict(),
            "youtube_title": yt_title,
            "x_weighted_length": x_weighted_length(caption) if "x" in platforms else None,
            "credential_missing": cred_missing,
            "errors": report.errors,
            "warnings": report.warnings,
            "notes": report.notes,
            "results": [],
            "failures": [],
        }
        if args.json:
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0 if report.ok else 1

        mode_label = "LIVE PUBLISH" if live_mode else "DRY-RUN PREVIEW"
        print(f"=== {mode_label} ===")
        print(f"Profile:   {profile}")
        print(f"Platforms: {', '.join(platforms)}")
        print(
            f"Video:     {video.path.name} ({video.size_bytes / (1024 * 1024):.2f} MB, "
            f"{video.codec_name}, {video.width}x{video.height} [{video.aspect_label}], "
            f"{video.duration_seconds:.2f}s, sha256={video.sha256[:12]})"
        )
        if yt_title is not None:
            eff_privacy = "private" if args.publish_at else args.privacy
            sched = f", publish_at={args.publish_at}" if args.publish_at else ""
            print(f"YT Title:  {yt_title} ({len(yt_title)}/{YOUTUBE_MAX_TITLE_CHARS} chars)")
            print(f"YT Status: privacy={eff_privacy}{sched}, tags={yt_tags}")
        if "instagram" in platforms:
            if args.video_url:
                ig_src = f"explicit URL ({args.video_url})"
            elif env.get("R2_BUCKET") and env.get("R2_PUBLIC_BASE_URL"):
                ig_src = f"auto-upload to R2 bucket '{env['R2_BUCKET']}' (cleanup_r2={bool(args.cleanup_r2)})"
            else:
                ig_src = "not configured (pass --video-url or set R2_BUCKET + R2_PUBLIC_BASE_URL)"
            print(f"IG Source: {ig_src}")
        if "x" in platforms:
            x_len = x_weighted_length(caption)
            chunk_count = len(compute_chunk_ranges(video.size_bytes, X_CHUNK_SIZE))
            print(f"X Length:  {x_len}/{X_MAX_WEIGHTED_CHARS} weighted chars, {chunk_count} chunk(s) of <= 4 MB")
        print(f"Caption:   {caption}")

        if cred_missing and not live_mode:
            print("\nCredential readiness:")
            for platform in platforms:
                if platform in cred_missing:
                    print(f"  - {platform}: NOT CONFIGURED (missing: {', '.join(cred_missing[platform])})")
                else:
                    print(f"  - {platform}: ready")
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
        if not args.confirm_publish and not args.dry_run:
            print("\nDry-run only: pass --confirm-publish to execute live publishing.")
        else:
            print("\nDry-run passed. No API calls were made.")
        return 0

    results: List[Dict[str, str]] = []
    failures: List[Dict[str, str]] = []

    for platform in platforms:
        try:
            if platform == "youtube":
                assert yt_title is not None
                post_id, post_url = publish_youtube_short(
                    video=video,
                    title=yt_title,
                    caption=caption,
                    tags=yt_tags,
                    privacy=args.privacy,
                    publish_at=args.publish_at,
                    env=env,
                    token_path=token_path,
                )
            elif platform == "instagram":
                post_id, post_url, cleanup_note = publish_instagram_reel(
                    video=video,
                    caption=caption,
                    profile=profile,
                    env=env,
                    video_url=args.video_url,
                    cleanup_r2=bool(args.cleanup_r2),
                )
                if cleanup_note and not args.json:
                    print(f"[instagram] {cleanup_note}")
            elif platform == "x":
                post_id, post_url = publish_x_video(
                    video=video,
                    caption=caption,
                    env=env,
                )
            else:
                raise ShortpostError(f"Unsupported platform: {platform}")

            append_ledger_entry(
                ledger_path=ledger_path,
                profile=profile,
                platform=platform,
                video=video,
                caption=caption,
                post_id=post_id,
                url=post_url,
            )
            results.append({"platform": platform, "post_id": post_id, "url": post_url})
            if not args.json:
                print(f"[{platform}] PUBLISHED id={post_id} url={post_url}")
        except ShortpostError as exc:
            safe_msg = redact_secrets(str(exc), env=env)
            failures.append({"platform": platform, "error": safe_msg})
            if not args.json:
                print(f"[{platform}] FAILED: {safe_msg}", file=sys.stderr)

    if args.json:
        print(
            json.dumps(
                {
                    "mode": "live",
                    "ok": not failures,
                    "profile": profile,
                    "platforms": platforms,
                    "video": video.to_dict(),
                    "results": results,
                    "failures": failures,
                    "warnings": report.warnings,
                    "notes": report.notes,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print(f"\nSummary: {len(results)} succeeded, {len(failures)} failed.")
    return 0 if not failures else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shortpost",
        description="Zero-dependency direct-API video publisher for Instagram Reels, YouTube Shorts, and X.",
    )
    parser.add_argument("--version", action="version", version=f"shortpost {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_doc = sub.add_parser("doctor", help="Check credentials, permissions, R2, and tools for a profile.")
    p_doc.add_argument("--profile", default=DEFAULT_PROFILE, help="Profile name (default: default).")
    p_doc.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_doc.set_defaults(func=cmd_doctor)

    p_val = sub.add_parser("validate", help="Run offline ffprobe, caption, and duplicate-ledger checks.")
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
    p_val.add_argument("--force", action="store_true", help="Ignore 24-hour duplicate-post ledger matches.")
    p_val.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_val.set_defaults(func=cmd_validate)

    p_hist = sub.add_parser("history", help="Inspect the local JSONL publish ledger.")
    p_hist.add_argument("--profile", help="Filter by profile name.")
    p_hist.add_argument("--platform", help="Filter by platform (instagram, youtube, x).")
    p_hist.add_argument("--limit", type=int, default=20, help="Maximum entries to show (default: 20).")
    p_hist.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_hist.set_defaults(func=cmd_history)

    p_auth = sub.add_parser("auth", help="Run platform authentication helpers.")
    auth_sub = p_auth.add_subparsers(dest="auth_platform", required=True)

    p_auth_yt = auth_sub.add_parser("youtube", help="Run local loopback OAuth2 flow for YouTube uploads.")
    p_auth_yt.add_argument("--profile", default=DEFAULT_PROFILE, help="Profile name (default: default).")
    p_auth_yt.add_argument("--port", type=int, default=0, help="Localhost port for callback (default: 0 = auto).")
    p_auth_yt.add_argument("--no-browser", action="store_true", help="Print URL without opening browser.")
    p_auth_yt.set_defaults(func=cmd_auth_youtube)

    p_auth_ig = auth_sub.add_parser(
        "instagram", help="Exchange Meta short-lived token for 60-day token and discover IG Business IDs."
    )
    p_auth_ig.add_argument("--profile", default=DEFAULT_PROFILE, help="Profile name (default: default).")
    p_auth_ig.add_argument("--short-token", required=True, help="Short-lived Meta Graph API user access token.")
    p_auth_ig.add_argument("--save", action="store_true", help="Write credentials directly to profile .env (0600).")
    p_auth_ig.set_defaults(func=cmd_auth_instagram)

    p_pub = sub.add_parser("publish", help="Validate, preview, and publish a short-form .mp4 video.")
    p_pub.add_argument("--profile", default=DEFAULT_PROFILE, help="Profile name (default: default).")
    p_pub.add_argument("--platforms", required=True, help="Comma-separated targets: instagram,youtube,x.")
    p_pub.add_argument("--video", required=True, help="Path to local .mp4 video file.")
    pub_cap = p_pub.add_mutually_exclusive_group(required=True)
    pub_cap.add_argument("--caption-file", help="Path to UTF-8 text file containing caption/post body.")
    pub_cap.add_argument("--caption", help="Inline caption/post text.")
    p_pub.add_argument("--title", help="YouTube title (<= 100 chars; defaults to first line of caption).")
    p_pub.add_argument("--tags", help="Comma-separated YouTube tags.")
    p_pub.add_argument("--privacy", choices=("public", "unlisted", "private"), default="public")
    p_pub.add_argument("--publish-at", help="Optional ISO8601 UTC/offset schedule timestamp for YouTube.")
    p_pub.add_argument("--append-shorts-tag", action="store_true", help="Append ' #Shorts' to YouTube title.")
    p_pub.add_argument("--video-url", help="Public HTTPS video URL for Instagram Reels (skips R2 upload).")
    p_pub.add_argument("--cleanup-r2", action="store_true", help="Delete temp R2 object after IG publish.")
    p_pub.add_argument("--dry-run", action="store_true", help="Run preview without API calls.")
    p_pub.add_argument("--confirm-publish", action="store_true", help="Required flag to execute live publishing.")
    p_pub.add_argument("--force", action="store_true", help="Override 24-hour duplicate-post ledger guard.")
    p_pub.add_argument("--json", action="store_true", help="Output structured JSON.")
    p_pub.set_defaults(func=cmd_publish)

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
