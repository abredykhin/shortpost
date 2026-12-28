"""End-to-end CLI tests for dry-run safety gating, multi-platform publish, and secret hygiene."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from shortpost import cli, config, http, ledger
from shortpost.probe import VideoInfo, compute_sha256


class TestEndToEndCli(unittest.TestCase):
    def _setup_workspace(self, tmp: str) -> tuple[Path, Path, Path, VideoInfo]:
        cfg_dir = Path(tmp) / "cfg"
        data_dir = Path(tmp) / "data"
        video_file = Path(tmp) / "clip.mp4"
        video_file.write_bytes(b"fake-mp4-content-123456")

        secret_val = "SUPER_SECRET_TOKEN_XYZ_987654"
        config.atomic_write_secret(
            cfg_dir / "acme.env",
            f"IG_USER_ID=17841400001\n"
            f"IG_ACCESS_TOKEN={secret_val}\n"
            f"YOUTUBE_CLIENT_ID=yt_cid\n"
            f"YOUTUBE_CLIENT_SECRET={secret_val}\n"
            f"X_API_KEY={secret_val}\n"
            f"X_API_SECRET={secret_val}\n"
            f"X_ACCESS_TOKEN={secret_val}\n"
            f"X_ACCESS_TOKEN_SECRET={secret_val}\n",
        )
        config.atomic_write_secret(
            cfg_dir / "acme_youtube_token.json",
            json.dumps(
                {
                    "access_token": secret_val,
                    "refresh_token": "REF_TOK_123",
                    "expires_at": "2099-01-01T00:00:00Z",
                }
            ),
        )
        fake_info = VideoInfo(
            path=video_file,
            size_bytes=video_file.stat().st_size,
            sha256=compute_sha256(video_file),
            codec_name="h264",
            width=1080,
            height=1920,
            duration_seconds=18.0,
            container_format="mov,mp4",
        )
        return cfg_dir, data_dir, video_file, fake_info

    def test_dry_run_default_blocks_network_and_dedup_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir, data_dir, video_file, fake_info = self._setup_workspace(tmp)
            secret_val = "SUPER_SECRET_TOKEN_XYZ_987654"
            env_patch = {
                "SHORTPOST_CONFIG_DIR": str(cfg_dir),
                "SHORTPOST_DATA_DIR": str(data_dir),
            }
            with mock.patch.dict(os.environ, env_patch), mock.patch.object(
                cli, "probe_video", return_value=fake_info
            ), mock.patch.object(
                http, "http_request", side_effect=AssertionError("Network must not be called in dry-run")
            ):
                # 1. Omitting --confirm-publish defaults to safe dry-run
                out = io.StringIO()
                err = io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc = cli.main(
                        [
                            "publish",
                            "--profile",
                            "acme",
                            "--platforms",
                            "x",
                            "--video",
                            str(video_file),
                            "--caption",
                            "Testing safe default preview without confirm flag.",
                        ]
                    )
                self.assertEqual(rc, 0, msg=err.getvalue())
                self.assertIn("DRY-RUN PREVIEW", out.getvalue())
                self.assertIn("pass --confirm-publish", out.getvalue())
                self.assertNotIn(secret_val, out.getvalue())
                self.assertFalse((data_dir / "published.jsonl").exists())

                # 2. --dry-run overrides --confirm-publish
                out_both = io.StringIO()
                with redirect_stdout(out_both):
                    rc_both = cli.main(
                        [
                            "publish",
                            "--profile",
                            "acme",
                            "--platforms",
                            "x",
                            "--video",
                            str(video_file),
                            "--caption",
                            "Dry run takes precedence.",
                            "--dry-run",
                            "--confirm-publish",
                            "--json",
                        ]
                    )
                self.assertEqual(rc_both, 0)
                parsed_both = json.loads(out_both.getvalue())
                self.assertEqual(parsed_both["mode"], "dry_run")
                self.assertTrue(parsed_both["ok"])

                # 3. Duplicate in ledger blocks publish unless --force is passed
                ledger.append_ledger_entry(
                    data_dir / "published.jsonl",
                    "acme",
                    "x",
                    fake_info,
                    "Prior post",
                    "999",
                    "https://x.com/i/web/status/999",
                )
                out_dup = io.StringIO()
                with redirect_stdout(out_dup):
                    rc_dup = cli.main(
                        [
                            "publish",
                            "--profile",
                            "acme",
                            "--platforms",
                            "x",
                            "--video",
                            str(video_file),
                            "--caption",
                            "Second try.",
                            "--dry-run",
                        ]
                    )
                self.assertEqual(rc_dup, 1)
                self.assertIn("duplicate video", out_dup.getvalue())

                # 4. --force overrides duplicate block
                out_force = io.StringIO()
                with redirect_stdout(out_force):
                    rc_force = cli.main(
                        [
                            "publish",
                            "--profile",
                            "acme",
                            "--platforms",
                            "x",
                            "--video",
                            str(video_file),
                            "--caption",
                            "Second try with force.",
                            "--dry-run",
                            "--force",
                        ]
                    )
                self.assertEqual(rc_force, 0)

    def test_live_multi_platform_partial_failure_records_successes_and_redacts_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir, data_dir, video_file, fake_info = self._setup_workspace(tmp)
            secret_val = "SUPER_SECRET_TOKEN_XYZ_987654"
            env_patch = {
                "SHORTPOST_CONFIG_DIR": str(cfg_dir),
                "SHORTPOST_DATA_DIR": str(data_dir),
            }
            with mock.patch.dict(os.environ, env_patch), mock.patch.object(
                cli, "probe_video", return_value=fake_info
            ), mock.patch.object(
                cli,
                "publish_instagram_reel",
                return_value=("ig_111", "https://www.instagram.com/reel/ig_111/", None),
            ), mock.patch.object(
                cli,
                "publish_youtube_short",
                return_value=("yt_222", "https://youtube.com/shorts/yt_222"),
            ), mock.patch.object(
                cli,
                "publish_x_video",
                side_effect=config.ShortpostError(f"X API failed with token {secret_val}"),
            ):
                out = io.StringIO()
                with redirect_stdout(out):
                    rc = cli.main(
                        [
                            "publish",
                            "--profile",
                            "acme",
                            "--platforms",
                            "instagram,youtube,x",
                            "--video",
                            str(video_file),
                            "--video-url",
                            "https://cdn.example.com/clip.mp4",
                            "--caption",
                            "Multi-platform release clip.",
                            "--title",
                            "Multi-platform release clip",
                            "--confirm-publish",
                            "--json",
                        ]
                    )

            self.assertEqual(rc, 1)
            raw_json = out.getvalue()
            self.assertNotIn(secret_val, raw_json)
            parsed = json.loads(raw_json)
            self.assertEqual(parsed["mode"], "live")
            self.assertFalse(parsed["ok"])
            self.assertEqual([r["platform"] for r in parsed["results"]], ["instagram", "youtube"])
            self.assertEqual(len(parsed["failures"]), 1)
            self.assertEqual(parsed["failures"][0]["platform"], "x")
            self.assertIn("[REDACTED]", parsed["failures"][0]["error"])

            # Verify ledger recorded only the 2 succeeded platforms
            entries = ledger.read_ledger_entries(data_dir / "published.jsonl")
            self.assertEqual([e["platform"] for e in entries], ["instagram", "youtube"])


if __name__ == "__main__":
    unittest.main()
