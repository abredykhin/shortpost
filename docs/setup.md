# Credential Setup Guide

`shortpost` publishes `.mp4` short-form clips directly to **Instagram Reels**, **YouTube Shorts**, and **X** using official free APIs, Python 3.10+ stdlib, and `ffprobe`.

## 1. Create a Profile File (Outside Git)

Keep credentials outside any git repository with strict `0600` permissions:

```bash
mkdir -p ~/.config/shortpost
chmod 700 ~/.config/shortpost
touch ~/.config/shortpost/acme.env
chmod 600 ~/.config/shortpost/acme.env
```

Use `default.env` for the default profile (`--profile default`), or create separate files like `acme.env` and `indie-app.env` for multiple brands.

Template for `~/.config/shortpost/acme.env`:

```bash
# Instagram Reels (Meta Graph API v22.0)
META_APP_ID=
META_APP_SECRET=
IG_USER_ID=
IG_ACCESS_TOKEN=
IG_TOKEN_EXPIRES_AT=

# Optional: Cloudflare R2 temporary hosting for Instagram local .mp4 uploads
R2_BUCKET=
R2_PUBLIC_BASE_URL=
# Option A (pure-stdlib S3 SigV4, no wrangler needed):
R2_ACCOUNT_ID=
R2_ACCESS_KEY_ID=
R2_SECRET_ACCESS_KEY=
# Option B: leave R2_ACCOUNT_ID/KEYS blank to use local `wrangler`

# YouTube Shorts (YouTube Data API v3)
YOUTUBE_CLIENT_ID=
YOUTUBE_CLIENT_SECRET=

# X / Twitter (OAuth 1.0a User Context)
X_API_KEY=
X_API_SECRET=
X_ACCESS_TOKEN=
X_ACCESS_TOKEN_SECRET=
```

Verify your profile at any time:

```bash
shortpost doctor --profile acme
```

---

## 2. YouTube Shorts (YouTube Data API v3)

Google's default free quota is 10,000 units/day (~6 uploads/day at 1,600 units per video).

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create a project (for example, `acme-shortpost`).
2. Go to **APIs & Services -> Library**, search for **YouTube Data API v3**, and click **Enable**.
3. Go to **Google Auth Platform -> Audience** (or **OAuth consent screen**):
   - Choose **External**.
   - Add your Google account email under **Test users** (stays free in Testing mode; note that unverified test-mode apps default API uploads to private until verified by Google).
4. Go to **Clients -> Create Client -> Desktop app**.
5. Copy **Client ID** and **Client Secret** into `YOUTUBE_CLIENT_ID` and `YOUTUBE_CLIENT_SECRET` in `~/.config/shortpost/<profile>.env`.
6. Run the local loopback OAuth flow once per profile:

```bash
shortpost auth youtube --profile acme
```

`shortpost` opens your browser, listens on `127.0.0.1`, exchanges the authorization code for a refresh token, and writes `~/.config/shortpost/acme_youtube_token.json` (`0600`). Future publishes refresh the access token automatically.

---

## 3. Instagram Reels (Meta Graph API v22.0)

Meta's Instagram Graph API is free (up to 50 published posts per 24h) and requires an **Instagram Professional (Business or Creator)** account linked to a **Facebook Page**.

1. In Instagram app settings, switch the account to **Professional (Business or Creator)** and link it to a Facebook Page you manage.
2. Open [Meta for Developers](https://developers.facebook.com/) -> **My Apps -> Create App -> Other -> Business**.
3. Copy **App ID** and **App Secret** (from **App settings -> Basic**) into `META_APP_ID` and `META_APP_SECRET` in `<profile>.env`.
4. Add the **Instagram** / **Facebook Login for Business** products if prompted.
5. Open [Graph API Explorer](https://developers.facebook.com/tools/explorer/):
   - Select your app on the right.
   - Add permissions: `instagram_basic`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement`.
   - Click **Generate Access Token** and approve your Facebook Page and Instagram account.
6. Exchange the short-lived token for a 60-day token and discover your `IG_USER_ID`:

```bash
shortpost auth instagram --profile acme --short-token "PASTE_SHORT_TOKEN" --save
```

Omit `--save` if you prefer `shortpost` to print the `IG_USER_ID`, `IG_ACCESS_TOKEN`, and `IG_TOKEN_EXPIRES_AT` lines instead of writing them directly.

7. Every ~55 days, run `shortpost doctor --profile acme` to check expiry and re-run `shortpost auth instagram` to renew.

---

## 4. Optional: Cloudflare R2 Temp Bucket for Instagram

Instagram's Graph API pulls Reels video files from a public `https://` URL instead of accepting a direct multipart upload. You can pass `--video-url https://...` manually, or let `shortpost` upload local `.mp4` files to a Cloudflare R2 bucket (10 GB/mo free, zero egress fees) and remove them afterward with `--cleanup-r2`.

1. In Cloudflare Dashboard -> **R2 Object Storage**, create a bucket (for example, `acme-social-tmp`).
2. Under the bucket's **Settings -> Public access**, enable the `r2.dev` subdomain or attach a custom domain such as `media.example.com`.
3. Optional: add an R2 Lifecycle Rule to auto-delete objects after 7 days as a safety net.
4. Choose one upload transport:
   - **Pure-stdlib S3 SigV4 (no Node/wrangler required):** Create an R2 API Token with Object Read & Write access to that bucket and set `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, and `R2_SECRET_ACCESS_KEY` alongside `R2_BUCKET` and `R2_PUBLIC_BASE_URL`.
   - **Wrangler fallback:** Run `npx wrangler login` once and set only `R2_BUCKET` and `R2_PUBLIC_BASE_URL`.

---

## 5. X / Twitter (API v2 Chunked Media Upload + `/2/tweets`)

`shortpost` uploads video through X's current API v2 chunked media endpoints (`/2/media/upload/initialize`, `/{id}/append`, `/{id}/finalize`, `?command=STATUS`) and posts via `POST /2/tweets`.

1. Open [X Developer Portal](https://developer.x.com/en/portal/dashboard) and configure a Project & App with **Read and write** permissions.
2. Choose either supported User Context auth flow:
   - **OAuth 2.0 User Context (recommended for v2):** Request scopes `tweet.write`, `users.read`, and `media.write`, then set `X_OAUTH2_ACCESS_TOKEN` in `~/.config/shortpost/<profile>.env`.
   - **OAuth 1.0a User Context:** Under **Keys and tokens**, copy **API Key** (`X_API_KEY`), **API Key Secret** (`X_API_SECRET`), and generate **Access Token and Secret** (`X_ACCESS_TOKEN`, `X_ACCESS_TOKEN_SECRET`) *after* enabling Read and write permissions.
3. Save credentials in `~/.config/shortpost/<profile>.env` and verify `chmod 600`.

---

## 6. Environment Overrides

For CI runners, containers, or isolated test runs:

- `SHORTPOST_HOME`: overrides both config and ledger root directory
- `SHORTPOST_CONFIG_DIR`: overrides where `<profile>.env` and `<profile>_youtube_token.json` live
- `SHORTPOST_DATA_DIR`: overrides where `published.jsonl` lives
