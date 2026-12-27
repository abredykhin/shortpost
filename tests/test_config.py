"""Unit tests for profile config, 0600 permissions, env parsing, and secret redaction."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shortpost import config


class TestConfigAndSecrets(unittest.TestCase):
    def test_profile_paths_and_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp)
            acme_env = config.get_profile_env_path("acme", cfg)
            indie_env = config.get_profile_env_path("indie-app", cfg)
            self.assertNotEqual(acme_env, indie_env)

            config.atomic_write_secret(
                acme_env,
                '# comment\nexport IG_USER_ID=111\nIG_ACCESS_TOKEN="secret_acme_tok"\n',
            )
            config.atomic_write_secret(indie_env, "IG_USER_ID=222\n")

            self.assertEqual(stat.S_IMODE(acme_env.stat().st_mode), 0o600)
            self.assertIsNone(config.check_secret_file_permissions(acme_env))

            os.chmod(acme_env, 0o644)
            warn = config.check_secret_file_permissions(acme_env)
            self.assertIsNotNone(warn)
            self.assertIn("chmod 600", warn or "")

            parsed_acme = config.parse_env_file(acme_env)
            parsed_indie = config.parse_env_file(indie_env)
            self.assertEqual(parsed_acme["IG_USER_ID"], "111")
            self.assertEqual(parsed_acme["IG_ACCESS_TOKEN"], "secret_acme_tok")
            self.assertEqual(parsed_indie["IG_USER_ID"], "222")

    def test_upsert_env_values_preserves_comments_and_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / "acme.env"
            config.atomic_write_secret(
                env_path,
                "# Header comment\nIG_USER_ID=old\nX_API_KEY=keepme\n",
            )
            config.upsert_env_values(
                env_path,
                {"IG_USER_ID": "new_id", "IG_ACCESS_TOKEN": "new_tok"},
            )
            text = env_path.read_text(encoding="utf-8")
            self.assertIn("# Header comment", text)
            self.assertIn("IG_USER_ID=new_id", text)
            self.assertIn("X_API_KEY=keepme", text)
            self.assertIn("IG_ACCESS_TOKEN=new_tok", text)
            self.assertEqual(stat.S_IMODE(env_path.stat().st_mode), 0o600)

    def test_profile_name_rejects_path_traversal(self) -> None:
        for bad in ("", "../evil", "a/b", ".hidden", "has space", "x" * 40):
            with self.assertRaises(config.ShortpostError):
                config.validate_profile_name(bad)
        self.assertEqual(config.validate_profile_name("indie-app_1"), "indie-app_1")

    def test_env_dir_overrides(self) -> None:
        with mock.patch.dict(os.environ, {"SHORTPOST_HOME": "/tmp/sp-home"}, clear=True):
            self.assertEqual(config.get_config_dir(), Path("/tmp/sp-home"))
            self.assertEqual(config.get_data_dir(), Path("/tmp/sp-home"))
        with mock.patch.dict(
            os.environ,
            {
                "SHORTPOST_HOME": "/tmp/sp-home",
                "SHORTPOST_CONFIG_DIR": "/tmp/sp-cfg",
                "SHORTPOST_DATA_DIR": "/tmp/sp-data",
            },
            clear=True,
        ):
            self.assertEqual(config.get_config_dir(), Path("/tmp/sp-cfg"))
            self.assertEqual(config.get_data_dir(), Path("/tmp/sp-data"))

    def test_secret_redaction(self) -> None:
        env = {
            "IG_ACCESS_TOKEN": "IG_SUPER_SECRET_123456",
            "X_API_SECRET": "X_SECRET_999999",
            "IG_USER_ID": "1234567890",
        }
        raw = "Failed for user 1234567890 with token IG_SUPER_SECRET_123456 and X_SECRET_999999 and EXTRA_SECRET_ABC"
        redacted = config.redact_secrets(raw, env=env, extra=("EXTRA_SECRET_ABC",))
        self.assertNotIn("IG_SUPER_SECRET_123456", redacted)
        self.assertNotIn("X_SECRET_999999", redacted)
        self.assertNotIn("EXTRA_SECRET_ABC", redacted)
        self.assertIn("1234567890", redacted)
        self.assertEqual(redacted.count("[REDACTED]"), 3)

    def test_parse_platforms_deduplicates_and_validates(self) -> None:
        self.assertEqual(config.parse_platforms("instagram, youtube, instagram"), ["instagram", "youtube"])
        with self.assertRaises(config.ShortpostError):
            config.parse_platforms("tiktok")
        with self.assertRaises(config.ShortpostError):
            config.parse_platforms(" , ")

    def test_iso_datetime_requires_timezone(self) -> None:
        dt_obj = config.parse_iso_datetime("2026-12-28T16:00:00Z")
        self.assertEqual(config.format_iso_utc(dt_obj), "2026-12-28T16:00:00Z")
        with self.assertRaises(ValueError):
            config.parse_iso_datetime("2026-12-28T16:00:00")


if __name__ == "__main__":
    unittest.main()
