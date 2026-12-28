"""Unit tests for YouTube Data API v3 resumable uploads, scheduling, and loopback OAuth2."""

from __future__ import annotations

import datetime as dt
import json
import stat
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

from shortpost import config, youtube
from shortpost.probe import VideoInfo


class TestYouTubeShorts(unittest.TestCase):
    def test_token_cache_hit_and_refresh_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            token_path = Path(tmp) / "acme_youtube_token.json"
            now = dt.datetime(2026, 12, 27, 12, 0, 0, tzinfo=dt.timezone.utc)

            # Still valid (> 120s remaining) -> returns cached token with zero HTTP calls
            config.atomic_write_secret(
                token_path,
                json.dumps(
                    {
                        "access_token": "CACHED_TOK",
                        "refresh_token": "REF_TOK",
                        "expires_at": "2026-12-27T12:30:00Z",
                    }
                ),
            )
            with mock.patch.object(youtube, "http_json", side_effect=AssertionError("Should not refresh")):
                tok = youtube.refresh_youtube_access_token({}, token_path, now=now)
            self.assertEqual(tok, "CACHED_TOK")

            # Expired -> refreshes via Google token endpoint and persists with 0600 mode
            config.atomic_write_secret(
                token_path,
                json.dumps(
                    {
                        "access_token": "OLD_TOK",
                        "refresh_token": "REF_TOK_123",
                        "expires_at": "2026-12-27T11:00:00Z",
                    }
                ),
            )
            env = {"YOUTUBE_CLIENT_ID": "cid", "YOUTUBE_CLIENT_SECRET": "csecret"}
            with mock.patch.object(
                youtube,
                "http_json",
                return_value=(200, {}, {"access_token": "NEW_ACCESS_TOK", "expires_in": 3600}),
            ):
                new_tok = youtube.refresh_youtube_access_token(env, token_path, now=now)
            self.assertEqual(new_tok, "NEW_ACCESS_TOK")
            saved = json.loads(token_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["access_token"], "NEW_ACCESS_TOK")
            self.assertEqual(saved["refresh_token"], "REF_TOK_123")
            self.assertEqual(saved["expires_at"], "2026-12-27T13:00:00Z")
            self.assertEqual(stat.S_IMODE(token_path.stat().st_mode), 0o600)

    def test_resumable_chunked_upload_and_publish_at_forces_private(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "clip.mp4"
            payload_bytes = b"0123456789" * 10  # 100 bytes
            video_path.write_bytes(payload_bytes)
            video = VideoInfo(
                path=video_path,
                size_bytes=len(payload_bytes),
                sha256="2" * 64,
                codec_name="h264",
                width=1080,
                height=1920,
                duration_seconds=20.0,
            )
            token_path = Path(tmp) / "acme_youtube_token.json"
            captured_init: list[dict] = []
            captured_ranges: list[str] = []

            def fake_http_request(method, url, headers=None, data=None, **kwargs):
                if method == "POST":
                    captured_init.append(json.loads(data.decode("utf-8")))
                    return 200, {"location": "https://upload.example.com/session1"}, b""
                assert method == "PUT"
                captured_ranges.append(headers["Content-Range"])
                if len(captured_ranges) == 1:
                    return 308, {}, b""
                return 200, {}, json.dumps({"id": "ytVideoId99"}).encode("utf-8")

            with mock.patch.object(
                youtube, "refresh_youtube_access_token", return_value="VALID_TOKEN"
            ), mock.patch.object(youtube, "http_request", side_effect=fake_http_request):
                vid_id, vid_url = youtube.publish_youtube_short(
                    video=video,
                    title="Scheduled Short",
                    caption="Clip description",
                    tags=["python", "cli"],
                    privacy="public",
                    publish_at="2026-12-28T16:00:00Z",
                    env={},
                    token_path=token_path,
                    chunk_size=60,
                )

            self.assertEqual(vid_id, "ytVideoId99")
            self.assertEqual(vid_url, "https://youtube.com/shorts/ytVideoId99")
            self.assertEqual(captured_init[0]["status"]["privacyStatus"], "private")
            self.assertEqual(captured_init[0]["status"]["publishAt"], "2026-12-28T16:00:00Z")
            self.assertEqual(captured_init[0]["snippet"]["tags"], ["python", "cli"])
            self.assertEqual(captured_ranges, ["bytes 0-59/100", "bytes 60-99/100"])

    def test_loopback_oauth_callback_exchanges_code_and_saves_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            token_path = Path(tmp) / "acme_youtube_token.json"
            env = {"YOUTUBE_CLIENT_ID": "cid_123", "YOUTUBE_CLIENT_SECRET": "csec_456"}

            def trigger_callback(redirect_uri: str, auth_url: str) -> None:
                parsed = urllib.parse.urlsplit(auth_url)
                state = urllib.parse.parse_qs(parsed.query)["state"][0]
                cb_url = f"{redirect_uri}?code=AUTH_CODE_789&state={urllib.parse.quote(state)}"
                threading.Thread(
                    target=lambda: urllib.request.urlopen(cb_url, timeout=5).read(),
                    daemon=True,
                ).start()

            with mock.patch.object(
                youtube,
                "http_json",
                return_value=(
                    200,
                    {},
                    {
                        "access_token": "NEW_AT",
                        "refresh_token": "NEW_RT",
                        "expires_in": 3600,
                    },
                ),
            ):
                saved = youtube.run_youtube_oauth_loopback(
                    profile="acme",
                    env=env,
                    token_path=token_path,
                    port=0,
                    open_browser=False,
                    timeout=10.0,
                    on_ready=trigger_callback,
                )

            self.assertEqual(saved["access_token"], "NEW_AT")
            self.assertEqual(saved["refresh_token"], "NEW_RT")
            self.assertTrue(token_path.exists())
            self.assertEqual(stat.S_IMODE(token_path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
