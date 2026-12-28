# shortpost

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white)
![Zero Dependencies](https://img.shields.io/badge/dependencies-zero%20(stdlib)-2ea043?style=flat-square)
![IG Reels / YT Shorts / X](https://img.shields.io/badge/platforms-IG%20Reels%20%7C%20YT%20Shorts%20%7C%20X-1f6feb?style=flat-square)
![License: MIT](https://img.shields.io/badge/license-MIT-6e7681?style=flat-square)

**Zero-dependency Python CLI for publishing short-form videos directly to Instagram Reels, YouTube Shorts, and X with built-in safety guardrails.**

![shortpost overview](docs/assets/hero.png)

## ⚡ Why this exists

Indie founders, developers, and automation pipelines should not have to pay $30-$99/mo for a third-party social scheduler or hand OAuth tokens to a SaaS middleman just to post `.mp4` clips to Instagram Reels, YouTube Shorts, and X.

All three platforms expose official APIs you can call directly for $0/mo using standard HTTP. The catch is that wiring them up cleanly takes real plumbing (RFC 5849 OAuth 1.0a signing, 4 MB and 8 MB chunked uploads, loopback OAuth2 refresh, temporary HTTPS video hosting for Meta Graph API), and letting scripts or AI agents run direct publish commands without guardrails is risky. One retried tool call or wrong aspect ratio should never double-post a broken clip to a live account.

`shortpost` wraps all three official APIs in a single stdlib-only Python CLI with hard pre-flight checks and an explicit publish gate.

## 🤖 Built for AI agents and scripts

When AI coding agents (Claude Code, Codex, custom workflows) or CI jobs publish marketing clips, they need deterministic checks and hard safety rails:

- **Dry-run by default:** `shortpost publish` validates the video, lints the caption, checks credentials, and prints a full preview without making any API calls unless `--confirm-publish` is explicitly passed.
- **24-hour SHA-256 duplicate guard:** Every live publish is logged to a local JSONL ledger by `(profile, platform, video_sha256)`. A retried agent turn attempting to re-post the same file within 24 hours is blocked automatically unless `--force` is passed.
- **Structured `--json` output:** `validate`, `doctor`, `history`, and `publish` all support `--json` for clean machine parsing.
- **Strict secret isolation:** Credentials live outside your git repo in `~/.config/shortpost/<profile>.env` (`chmod 600`) and are scrubbed from HTTP and CLI error messages before printing.

## 🧱 Pipeline

```text
local clip.mp4 + caption
        |
        v
[1] Pre-flight validation (offline)
    - ffprobe: H.264/HEVC codec, rotation-aware aspect ratio, duration limits
    - Caption: X 280-char t.co URL weighting, YT 100-char title, URL & dash lint
    - Ledger:  24h SHA-256 duplicate-post check per (profile, platform)
        |
        v  (stops here unless --confirm-publish is passed)
[2] Direct official APIs (Python 3 stdlib only)
    - Instagram Reels: Meta Graph API v22.0 + optional Cloudflare R2 temp upload & cleanup
    - YouTube Shorts:  YouTube Data API v3 8 MB resumable upload + native publishAt schedule
    - X / Twitter:     API v2 /2/media/upload (4 MB chunked, OAuth 2.0 or 1.0a) + /2/tweets
        |
        v
[3] Append post ID, URL, and video SHA-256 to ~/.local/share/shortpost/published.jsonl
```

## 📦 Install

Requires Python 3.10+ and `ffprobe` (`brew install ffmpeg` on macOS, `sudo apt install ffmpeg` on Debian/Ubuntu). Zero Python dependencies.

```bash
# Run without installing via uvx
uvx --from git+https://github.com/abredykhin/shortpost.git shortpost --help

# Install globally with pipx
pipx install git+https://github.com/abredykhin/shortpost.git

# Or install into a virtualenv with pip
pip install git+https://github.com/abredykhin/shortpost.git
```

## 🛠️ Usage

Check credentials, token expiry, file permissions, and local tools for a profile:

```bash
shortpost doctor --profile acme
```

Validate a clip and caption offline (zero network calls):

```bash
shortpost validate \
  --profile acme \
  --platforms instagram,youtube \
  --video ./demo-9x16.mp4 \
  --caption "Ship faster with local-first video automation." \
  --title "Local-first short-form video publishing"
```

Preview a publish (safe dry-run by default because `--confirm-publish` is omitted):

```bash
shortpost publish \
  --profile acme \
  --platforms instagram,youtube \
  --video ./demo-9x16.mp4 \
  --caption-file ./caption.txt \
  --title "Local-first short-form video publishing" \
  --tags "devtools,python,automation"
```

Execute a live publish to Instagram Reels (auto-uploading to Cloudflare R2 and deleting the temp object afterward) and schedule YouTube Shorts via native `publishAt`:

```bash
shortpost publish \
  --profile acme \
  --platforms instagram,youtube \
  --video ./demo-9x16.mp4 \
  --caption-file ./caption.txt \
  --title "Local-first short-form video publishing" \
  --publish-at "2026-12-28T16:00:00Z" \
  --cleanup-r2 \
  --confirm-publish
```

Publish a 16:9 clip to X with JSON output for scripts or agents:

```bash
shortpost publish \
  --profile acme \
  --platforms x \
  --video ./demo-16x9.mp4 \
  --caption "Direct API publishing from Python stdlib. https://example.com/shortpost" \
  --confirm-publish \
  --json
```

Inspect recent publish history:

```bash
shortpost history --profile acme --limit 10
```

Run platform auth helpers (one-time per profile):

```bash
# Local loopback OAuth2 flow for YouTube Data API v3
shortpost auth youtube --profile acme

# Exchange a short-lived Meta Graph token for a 60-day token and discover IG_USER_ID
shortpost auth instagram --profile acme --short-token "PASTE_SHORT_TOKEN" --save
```

## 🔐 Profile setup

Store each brand or account profile outside any git repository with `0600` permissions:

```bash
mkdir -p ~/.config/shortpost
chmod 700 ~/.config/shortpost
touch ~/.config/shortpost/acme.env
chmod 600 ~/.config/shortpost/acme.env
```

Template for `~/.config/shortpost/acme.env`:

```bash
# Instagram Reels (Meta Graph API v22.0)
META_APP_ID=
META_APP_SECRET=
IG_USER_ID=
IG_ACCESS_TOKEN=
IG_TOKEN_EXPIRES_AT=

# Optional: Cloudflare R2 temporary hosting for Instagram local .mp4 uploads
# Option A: pure-stdlib S3 SigV4 (no wrangler needed)
R2_BUCKET=
R2_PUBLIC_BASE_URL=
R2_ACCOUNT_ID=
R2_ACCESS_KEY_ID=
R2_SECRET_ACCESS_KEY=
# Option B: omit R2_ACCOUNT_ID/KEYS to use local `wrangler r2 object put`

# YouTube Shorts (YouTube Data API v3)
YOUTUBE_CLIENT_ID=
YOUTUBE_CLIENT_SECRET=

# X / Twitter (API v2: OAuth 2.0 Bearer OR OAuth 1.0a User Context)
X_OAUTH2_ACCESS_TOKEN=
X_API_KEY=
X_API_SECRET=
X_ACCESS_TOKEN=
X_ACCESS_TOKEN_SECRET=
```

Directory overrides for CI or sandboxed environments:

- `SHORTPOST_HOME`: override both config and ledger root directory
- `SHORTPOST_CONFIG_DIR`: override profile `.env` and YouTube OAuth token directory (default `~/.config/shortpost`)
- `SHORTPOST_DATA_DIR`: override publish ledger directory (default `~/.local/share/shortpost`)

For step-by-step developer portal instructions (Meta Graph API, Google Cloud OAuth, X Developer Portal, and Cloudflare R2), see `docs/setup.md`.

## 🛡️ Safety guardrails

| Guardrail | What it catches |
| :--- | :--- |
| **Dry-run default** | Omitting `--confirm-publish` always runs an offline preview with zero network requests. |
| **24h SHA-256 ledger** | Blocks re-posting the exact same `.mp4` bytes to the same `(profile, platform)` within 24 hours unless `--force` is passed. |
| **Media validation (`ffprobe`)** | Rejects non-H.264/HEVC codecs, honors 90/270 rotation metadata, checks vertical 9:16 vs 16:9 aspect ratios, and flags duration limits (>60s Shorts, >90s Reels, >140s X). |
| **Caption linting** | Enforces X's 280-char limit with 23-char `t.co` URL weighting and CJK/emoji weighting, enforces YouTube's 100-char title limit, warns on unclickable raw URLs in IG/YT captions, and flags stray em dashes. |
| **Secret hygiene** | Warns when `.env` or token files are wider than `0600`, writes tokens atomically as `0600`, and redacts secret values from HTTP and CLI errors. |

## 🧪 Tests

Run the full stdlib test suite with zero third-party packages:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## 📄 License

[MIT](LICENSE) - Copyright (c) 2026 Anton Bredykhin.
