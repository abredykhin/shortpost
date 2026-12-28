"""Unit tests for Meta Graph API v22.0 Instagram Reels publishing and token helpers."""

from __future__ import annotations

import datetime as dt
import unittest
from pathlib import Path
from unittest import mock

from shortpost import instagram
from shortpost.config import ShortpostError
from shortpost.probe import VideoInfo


class TestInstagramReels(unittest.TestCase):
    def _sample_video(self) -> VideoInfo:
        return VideoInfo(
            path=Path("reel.mp4"),
            size_bytes=2048,
            sha256="1" * 64,
            codec_name="h264",
            width=1080,
            height=1920,
            duration_seconds=15.0,
        )

    def test_publish_reel_create_poll_publish_and_r2_cleanup(self) -> None:
        env = {
            "IG_USER_ID": "17841400001",
            "IG_ACCESS_TOKEN": "IG_TOKEN_SECRET_123",
            "R2_BUCKET": "tmp-reels",
            "R2_PUBLIC_BASE_URL": "https://pub.example.com",
        }
        responses = [
            (200, {}, {"id": "container_999"}),
            (200, {}, {"status_code": "IN_PROGRESS"}),
            (200, {}, {"status_code": "FINISHED"}),
            (200, {}, {"id": "media_777"}),
            (200, {}, {"permalink": "https://www.instagram.com/reel/ABC123/"}),
        ]

        with mock.patch.object(
            instagram, "r2_upload_video", return_value=("acme/reels/clip.mp4", "https://pub.example.com/acme/reels/clip.mp4")
        ) as mock_up, mock.patch.object(
            instagram, "r2_delete_object", return_value=(True, "Deleted R2 object tmp-reels/acme/reels/clip.mp4")
        ) as mock_del, mock.patch.object(
            instagram, "http_json", side_effect=responses
        ) as mock_http, mock.patch("time.sleep", return_value=None):
            media_id, permalink, cleanup = instagram.publish_instagram_reel(
                video=self._sample_video(),
                caption="Fresh release demo",
                profile="acme",
                env=env,
                video_url=None,
                cleanup_r2=True,
                poll_interval=0.01,
            )

        self.assertEqual(media_id, "media_777")
        self.assertEqual(permalink, "https://www.instagram.com/reel/ABC123/")
        self.assertIn("Deleted R2 object", cleanup or "")
        mock_up.assert_called_once()
        mock_del.assert_called_once_with("acme/reels/clip.mp4", env)
        self.assertEqual(mock_http.call_count, 5)

    def test_publish_reel_container_error_raises(self) -> None:
        env = {"IG_USER_ID": "17841400001", "IG_ACCESS_TOKEN": "IG_TOKEN_SECRET_123"}
        responses = [
            (200, {}, {"id": "container_bad"}),
            (200, {}, {"status_code": "ERROR", "status": "Unsupported audio codec"}),
        ]
        with mock.patch.object(instagram, "http_json", side_effect=responses):
            with self.assertRaises(ShortpostError) as ctx:
                instagram.publish_instagram_reel(
                    video=self._sample_video(),
                    caption="Demo",
                    profile="acme",
                    env=env,
                    video_url="https://cdn.example.com/reel.mp4",
                    cleanup_r2=False,
                )
        self.assertIn("Unsupported audio codec", str(ctx.exception))

    def test_exchange_token_and_discover_accounts(self) -> None:
        env = {"META_APP_ID": "app123", "META_APP_SECRET": "appsecret_999"}
        fixed_now = dt.datetime(2026, 12, 1, 0, 0, 0, tzinfo=dt.timezone.utc)
        responses = [
            (200, {}, {"access_token": "LONG_TOKEN_XYZ", "expires_in": 60 * 86400}),
            (
                200,
                {},
                {
                    "data": [
                        {
                            "id": "page_1",
                            "name": "Acme Page",
                            "instagram_business_account": {"id": "ig_555", "username": "acmehq"},
                        }
                    ]
                },
            ),
        ]
        with mock.patch.object(instagram, "http_json", side_effect=responses):
            long_tok, expires_at, discovered = instagram.exchange_instagram_token(
                "SHORT_TOK_123", env, now=fixed_now
            )
        self.assertEqual(long_tok, "LONG_TOKEN_XYZ")
        self.assertEqual(expires_at, "2027-01-30T00:00:00Z")
        self.assertEqual(len(discovered), 1)
        self.assertEqual(discovered[0]["ig_id"], "ig_555")

    def test_token_status_expiry_diagnostics(self) -> None:
        now = dt.datetime(2026, 12, 27, 0, 0, 0, tzinfo=dt.timezone.utc)
        active = instagram.inspect_instagram_token_status(
            {"IG_USER_ID": "1", "IG_ACCESS_TOKEN": "tok", "IG_TOKEN_EXPIRES_AT": "2027-01-06T00:00:00Z"},
            now=now,
        )
        self.assertTrue(active["configured"])
        self.assertFalse(active["expired"])
        self.assertEqual(active["days_remaining"], 10.0)

        expired = instagram.inspect_instagram_token_status(
            {"IG_USER_ID": "1", "IG_ACCESS_TOKEN": "tok", "IG_TOKEN_EXPIRES_AT": "2026-12-20T00:00:00Z"},
            now=now,
        )
        self.assertTrue(expired["expired"])


if __name__ == "__main__":
    unittest.main()
