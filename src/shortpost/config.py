"""Profile configuration, secret file hygiene, and shared domain helpers."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence

SUPPORTED_PLATFORMS = ("instagram", "youtube", "x")
DEFAULT_PROFILE = "default"
PROFILE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}$")

SECRET_ENV_KEYS = frozenset(
    {
        "META_APP_SECRET",
        "IG_ACCESS_TOKEN",
        "YOUTUBE_CLIENT_SECRET",
        "X_OAUTH2_ACCESS_TOKEN",
        "X_API_KEY",
        "X_API_SECRET",
        "X_ACCESS_TOKEN",
        "X_ACCESS_TOKEN_SECRET",
        "R2_ACCESS_KEY_ID",
        "R2_SECRET_ACCESS_KEY",
    }
)


class ShortpostError(Exception):
    """Domain error with a clear user-facing message."""


def get_config_dir() -> Path:
    """Return directory containing `<profile>.env` and OAuth token files."""
    override = os.environ.get("SHORTPOST_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    home_override = os.environ.get("SHORTPOST_HOME")
    if home_override:
        return Path(home_override).expanduser()
    return Path.home() / ".config" / "shortpost"


def get_data_dir() -> Path:
    """Return directory containing `published.jsonl`."""
    override = os.environ.get("SHORTPOST_DATA_DIR")
    if override:
        return Path(override).expanduser()
    home_override = os.environ.get("SHORTPOST_HOME")
    if home_override:
        return Path(home_override).expanduser()
    return Path.home() / ".local" / "share" / "shortpost"


def validate_profile_name(profile: str) -> str:
    """Ensure profile name is a safe single path token."""
    if not profile or not PROFILE_NAME_RE.match(profile):
        raise ShortpostError(
            f"Invalid profile name '{profile}'. Use letters, digits, hyphens, or underscores."
        )
    return profile


def get_profile_env_path(profile: str, config_dir: Optional[Path] = None) -> Path:
    validate_profile_name(profile)
    base = config_dir if config_dir is not None else get_config_dir()
    return base / f"{profile}.env"


def get_youtube_token_path(profile: str, config_dir: Optional[Path] = None) -> Path:
    validate_profile_name(profile)
    base = config_dir if config_dir is not None else get_config_dir()
    return base / f"{profile}_youtube_token.json"


def get_ledger_path(data_dir: Optional[Path] = None) -> Path:
    base = data_dir if data_dir is not None else get_data_dir()
    return base / "published.jsonl"


def check_secret_file_permissions(path: Path) -> Optional[str]:
    """Return a warning if a secret file is readable by group or others."""
    if not path.exists():
        return None
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        return (
            f"Permissions on {path} are {oct(mode)} (too open). "
            f"Run: chmod 600 {path}"
        )
    return None


def parse_env_file(path: Path) -> Dict[str, str]:
    """Parse a KEY=VALUE .env file cleanly without executing shell code."""
    values: Dict[str, str] = {}
    if not path.exists():
        return values
    text = path.read_text(encoding="utf-8")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        val = raw_val.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key] = val
    return values


def atomic_write_secret(path: Path, content: str) -> None:
    """Atomically write a secret file with 0600 permissions inside a 0700 dir."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_", text=True)
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def upsert_env_values(path: Path, updates: Dict[str, str]) -> None:
    """Insert or update KEY=VALUE entries in a .env file while preserving comments."""
    existing_lines: List[str] = []
    if path.exists():
        existing_lines = path.read_text(encoding="utf-8").splitlines()
    remaining = dict(updates)
    out_lines: List[str] = []
    for line in existing_lines:
        stripped = line.strip()
        matched_key = None
        if stripped and not stripped.startswith("#") and "=" in stripped:
            candidate = stripped
            if candidate.startswith("export "):
                candidate = candidate[len("export ") :].strip()
            k = candidate.split("=", 1)[0].strip()
            if k in remaining:
                matched_key = k
        if matched_key is not None:
            out_lines.append(f"{matched_key}={remaining.pop(matched_key)}")
        else:
            out_lines.append(line)
    for k, v in remaining.items():
        out_lines.append(f"{k}={v}")
    atomic_write_secret(path, "\n".join(out_lines).rstrip("\n") + "\n")


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def format_iso_utc(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_datetime(value: str) -> dt.datetime:
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        raise ValueError("Timestamp must include a timezone offset or 'Z' (UTC).")
    return parsed.astimezone(dt.timezone.utc)


def redact_secrets(
    text: str, env: Optional[Dict[str, str]] = None, extra: Sequence[str] = ()
) -> str:
    """Scrub any known secret strings from text before printing."""
    result = text
    candidates: List[str] = []
    if env:
        for key in SECRET_ENV_KEYS:
            val = env.get(key)
            if val and len(val) >= 6:
                candidates.append(val)
    for item in extra:
        if item and len(item) >= 6:
            candidates.append(item)
    for secret in sorted(set(candidates), key=len, reverse=True):
        result = result.replace(secret, "[REDACTED]")
    return result


def parse_platforms(raw_csv: str) -> List[str]:
    """Parse and deduplicate a comma-separated platform list."""
    result: List[str] = []
    for item in raw_csv.split(","):
        name = item.strip().lower()
        if not name:
            continue
        if name not in SUPPORTED_PLATFORMS:
            raise ShortpostError(
                f"Unsupported platform '{name}'. Choose from: {', '.join(SUPPORTED_PLATFORMS)}."
            )
        if name not in result:
            result.append(name)
    if not result:
        raise ShortpostError("At least one platform must be specified via --platforms.")
    return result


def check_platform_credentials(
    platform: str,
    env: Dict[str, str],
    token_path: Path,
    video_url: Optional[str] = None,
) -> List[str]:
    """Return list of missing required credential items for a platform."""
    missing: List[str] = []
    if platform == "instagram":
        if not env.get("IG_USER_ID"):
            missing.append("IG_USER_ID")
        if not env.get("IG_ACCESS_TOKEN"):
            missing.append("IG_ACCESS_TOKEN")
        if not video_url:
            if not env.get("R2_BUCKET"):
                missing.append("R2_BUCKET (or pass --video-url)")
            if not env.get("R2_PUBLIC_BASE_URL"):
                missing.append("R2_PUBLIC_BASE_URL (or pass --video-url)")
    elif platform == "youtube":
        if not env.get("YOUTUBE_CLIENT_ID"):
            missing.append("YOUTUBE_CLIENT_ID")
        if not env.get("YOUTUBE_CLIENT_SECRET"):
            missing.append("YOUTUBE_CLIENT_SECRET")
        if not token_path.exists():
            missing.append(f"OAuth token file ({token_path.name}; run 'shortpost auth youtube')")
        else:
            try:
                tok = json.loads(token_path.read_text(encoding="utf-8"))
                if not tok.get("refresh_token") and not tok.get("access_token"):
                    missing.append("refresh_token in YouTube token file")
            except json.JSONDecodeError:
                missing.append("valid JSON in YouTube token file")
    elif platform == "x":
        for key in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET"):
            if not env.get(key):
                missing.append(key)
    return missing
