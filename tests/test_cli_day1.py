"""Unit tests for validate and doctor CLI subcommands."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from shortpost import cli, config
from shortpost.probe import VideoInfo


class TestCliValidateAndDoctor(unittest.TestCase):
    def test_validate_json_and_text_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video_file = Path(tmp) / "clip.mp4"
            video_file.write_bytes(b"fake-video-bytes")
            fake_info = VideoInfo(
                path=video_file,
                size_bytes=16,
                sha256="a" * 64,
                codec_name="h264",
                width=1080,
                height=1920,
                duration_seconds=18.5,
                container_format="mov,mp4",
            )
            with mock.patch.object(cli, "probe_video", return_value=fake_info):
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cli.main(
                        [
                            "validate",
                            "--profile",
                            "acme",
                            "--platforms",
                            "instagram,youtube",
                            "--video",
                            str(video_file),
                            "--caption",
                            "Ship short clips straight from your terminal.",
                            "--title",
                            "Terminal video publisher",
                            "--json",
                        ]
                    )
                self.assertEqual(rc, 0)
                parsed = json.loads(out.getvalue())
                self.assertTrue(parsed["ok"])
                self.assertEqual(parsed["youtube_title"], "Terminal video publisher")
                self.assertEqual(parsed["errors"], [])

    def test_doctor_never_leaks_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg"
            secret_val = "TOP_SECRET_VALUE_987654321"
            config.atomic_write_secret(
                cfg / "acme.env",
                f"X_API_KEY={secret_val}\nX_API_SECRET={secret_val}\n"
                f"X_ACCESS_TOKEN={secret_val}\nX_ACCESS_TOKEN_SECRET={secret_val}\n",
            )
            with mock.patch.dict(os.environ, {"SHORTPOST_HOME": str(cfg)}):
                out_text = io.StringIO()
                err = io.StringIO()
                with redirect_stdout(out_text), redirect_stderr(err):
                    rc = cli.main(["doctor", "--profile", "acme"])
                self.assertEqual(rc, 0, msg=err.getvalue())
                self.assertIn("X (Twitter): configured", out_text.getvalue())
                self.assertNotIn(secret_val, out_text.getvalue())

                out_json = io.StringIO()
                with redirect_stdout(out_json):
                    rc_json = cli.main(["doctor", "--profile", "acme", "--json"])
                self.assertEqual(rc_json, 0)
                parsed = json.loads(out_json.getvalue())
                self.assertTrue(parsed["platforms"]["x"]["configured"])
                self.assertNotIn(secret_val, out_json.getvalue())


if __name__ == "__main__":
    unittest.main()
