"""Unit tests for Cloudflare R2 temp hosting (SigV4 S3 and wrangler fallback)."""

from __future__ import annotations

import datetime as dt
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shortpost import r2
from shortpost.config import ShortpostError
from shortpost.probe import VideoInfo


class TestR2TempHosting(unittest.TestCase):
    def _make_video(self, tmp: str) -> VideoInfo:
        p = Path(tmp) / "My Clip (v1).mp4"
        data = b"mp4-binary-payload"
        p.write_bytes(data)
        return VideoInfo(
            path=p,
            size_bytes=len(data),
            sha256="abcdef123456" + "0" * 52,
            codec_name="h264",
            width=1080,
            height=1920,
            duration_seconds=10.0,
        )

    def test_sigv4_headers_deterministic_and_well_formed(self) -> None:
        fixed_now = dt.datetime(2026, 12, 27, 15, 30, 0, tzinfo=dt.timezone.utc)
        url, headers = r2.r2_sigv4_headers(
            method="PUT",
            account_id="acct123456",
            bucket="tmp-reels",
            object_key="acme/reels/clip.mp4",
            payload_sha256="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            access_key_id="AKIA_TEST_KEY",
            secret_access_key="SECRET_R2_KEY_VALUE",
            content_type="video/mp4",
            now=fixed_now,
        )
        self.assertEqual(url, "https://acct123456.r2.cloudflarestorage.com/tmp-reels/acme/reels/clip.mp4")
        self.assertEqual(headers["x-amz-date"], "20261227T153000Z")
        self.assertIn("AWS4-HMAC-SHA256 Credential=AKIA_TEST_KEY/20261227/auto/s3/aws4_request", headers["Authorization"])
        self.assertIn("SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date", headers["Authorization"])
        self.assertNotIn("SECRET_R2_KEY_VALUE", headers["Authorization"])

    def test_sigv4_upload_and_delete_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = self._make_video(tmp)
            env = {
                "R2_BUCKET": "tmp-reels",
                "R2_PUBLIC_BASE_URL": "https://pub-demo.r2.dev",
                "R2_ACCOUNT_ID": "acct123",
                "R2_ACCESS_KEY_ID": "key_123456",
                "R2_SECRET_ACCESS_KEY": "secret_987654",
            }
            calls: list[tuple[str, str]] = []

            def fake_s3(method, url, headers, data, env, timeout=180):
                calls.append((method, url))
                return 200

            with mock.patch.object(r2, "_r2_s3_request", side_effect=fake_s3):
                key, pub_url = r2.r2_upload_video(video, "acme", env)
                self.assertTrue(key.startswith("acme/reels/"))
                self.assertTrue(key.endswith(".mp4"))
                self.assertEqual(pub_url, f"https://pub-demo.r2.dev/{key}")
                ok, msg = r2.r2_delete_object(key, env)
                self.assertTrue(ok)
                self.assertIn("Deleted R2 object", msg)

            self.assertEqual([m for m, _ in calls], ["PUT", "DELETE"])

    def test_wrangler_fallback_and_validation_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video = self._make_video(tmp)
            with self.assertRaises(ShortpostError):
                r2.r2_upload_video(video, "acme", {"R2_BUCKET": "b", "R2_PUBLIC_BASE_URL": "http://bad"})

            env = {"R2_BUCKET": "tmp-reels", "R2_PUBLIC_BASE_URL": "https://media.example.com"}
            ok_proc = subprocess.CompletedProcess(args=["wrangler"], returncode=0, stdout="ok", stderr="")
            with mock.patch.object(r2, "resolve_wrangler_command", return_value=["wrangler"]), mock.patch.object(
                subprocess, "run", return_value=ok_proc
            ) as mock_run:
                key, pub_url = r2.r2_upload_video(video, "acme", env)
                self.assertTrue(pub_url.startswith("https://media.example.com/acme/reels/"))
                self.assertIn("put", mock_run.call_args.args[0])
                ok, _ = r2.r2_delete_object(key, env)
                self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()
