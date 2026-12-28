"""Unit tests for the 24-hour SHA-256 duplicate-post ledger and history CLI."""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from shortpost import cli, ledger
from shortpost.probe import VideoInfo


class TestLedger(unittest.TestCase):
    def _sample_video(self, sha: str = "deadbeef" * 8) -> VideoInfo:
        return VideoInfo(
            path=Path("demo.mp4"),
            size_bytes=1024,
            sha256=sha,
            codec_name="h264",
            width=1080,
            height=1920,
            duration_seconds=12.0,
        )

    def test_duplicate_window_and_profile_platform_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger_path = Path(tmp) / "published.jsonl"
            video = self._sample_video()
            t0 = dt.datetime(2026, 12, 27, 12, 0, 0, tzinfo=dt.timezone.utc)
            ledger.append_ledger_entry(
                ledger_path, "acme", "instagram", video, "Hello world", "12345", "https://ig.test/1", now=t0
            )

            # Within 24h on same (profile, platform, sha256) -> duplicate
            t_within = t0 + dt.timedelta(hours=23, minutes=59)
            dup = ledger.find_recent_duplicate(ledger_path, "acme", "instagram", video.sha256, now=t_within)
            self.assertIsNotNone(dup)
            self.assertEqual(dup["post_id"], "12345")

            # Different platform -> allowed
            self.assertIsNone(
                ledger.find_recent_duplicate(ledger_path, "acme", "youtube", video.sha256, now=t_within)
            )
            # Different profile -> allowed
            self.assertIsNone(
                ledger.find_recent_duplicate(ledger_path, "indie-app", "instagram", video.sha256, now=t_within)
            )
            # Past 24h -> allowed
            t_after = t0 + dt.timedelta(hours=24, seconds=1)
            self.assertIsNone(
                ledger.find_recent_duplicate(ledger_path, "acme", "instagram", video.sha256, now=t_after)
            )

    def test_corrupt_lines_skipped_and_history_cli_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger_path = Path(tmp) / "published.jsonl"
            ledger_path.write_text("not-json\n\n", encoding="utf-8")
            v1 = self._sample_video("a" * 64)
            v2 = self._sample_video("b" * 64)
            t0 = dt.datetime(2026, 12, 27, 10, 0, 0, tzinfo=dt.timezone.utc)
            ledger.append_ledger_entry(ledger_path, "acme", "x", v1, "First", "1", "https://x.com/i/web/status/1", now=t0)
            ledger.append_ledger_entry(
                ledger_path,
                "acme",
                "youtube",
                v2,
                "Second",
                "2",
                "https://youtube.com/shorts/2",
                now=t0 + dt.timedelta(minutes=5),
            )

            with mock.patch.dict(os.environ, {"SHORTPOST_HOME": tmp}):
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cli.main(["history", "--profile", "acme", "--platform", "youtube", "--json"])
                self.assertEqual(rc, 0)
                parsed = json.loads(out.getvalue())
                self.assertEqual(parsed["count"], 1)
                self.assertEqual(parsed["entries"][0]["post_id"], "2")


if __name__ == "__main__":
    unittest.main()
