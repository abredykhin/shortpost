"""Unit tests for RFC 5849 OAuth 1.0a signing and X chunked video upload + /2/tweets."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shortpost import x
from shortpost.config import ShortpostError
from shortpost.probe import VideoInfo


class TestXPublisher(unittest.TestCase):
    def test_rfc5849_twitter_reference_vector(self) -> None:
        url = "https://api.twitter.com/1.1/statuses/update.json?include_entities=true"
        body_params = {
            "status": "Hello Ladies + Gentlemen, a signed OAuth request!",
        }
        header = x.build_oauth1_header(
            method="POST",
            url=url,
            consumer_key="xvz1evFS4wEEPTGEFPHBog",
            consumer_secret="kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw",
            access_token="370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb",
            access_token_secret="LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE",
            body_params=body_params,
            nonce="kYjzVBB8Y0ZFabxSWbWovY3uYSQ2pTgmZeNu2VS4cg",
            timestamp="1318622958",
        )
        expected_sig = x.oauth1_percent_encode("hCtSmYh+iHYCEqBWrE7C7hYmtUk=")
        self.assertIn(f'oauth_signature="{expected_sig}"', header)
        self.assertTrue(header.startswith("OAuth "))

    def test_oauth1_percent_encoding_and_body_exclusion(self) -> None:
        self.assertEqual(x.oauth1_percent_encode("a/b c~d-e_f.g"), "a%2Fb%20c~d-e_f.g")
        h1 = x.build_oauth1_header(
            method="POST",
            url="https://api.twitter.com/2/tweets",
            consumer_key="ck",
            consumer_secret="cs",
            access_token="at",
            access_token_secret="ats",
            body_params=None,
            nonce="fixednonce",
            timestamp="1700000000",
        )
        h2 = x.build_oauth1_header(
            method="POST",
            url="https://api.twitter.com/2/tweets",
            consumer_key="ck",
            consumer_secret="cs",
            access_token="at",
            access_token_secret="ats",
            body_params={"text": "changes signature if included"},
            nonce="fixednonce",
            timestamp="1700000000",
        )
        self.assertNotEqual(h1, h2)

    def test_chunked_upload_status_polling_and_tweet_publish(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "demo.mp4"
            raw_bytes = b"ABCDEFGH" * 10  # 80 bytes -> 2 chunks at chunk_size=50
            video_path.write_bytes(raw_bytes)
            video = VideoInfo(
                path=video_path,
                size_bytes=len(raw_bytes),
                sha256="3" * 64,
                codec_name="h264",
                width=1920,
                height=1080,
                duration_seconds=12.0,
            )
            env = {
                "X_API_KEY": "ak",
                "X_API_SECRET": "as",
                "X_ACCESS_TOKEN": "at",
                "X_ACCESS_TOKEN_SECRET": "ats",
            }
            json_responses = [
                (200, {}, {"data": {"id": "999888"}}),  # INIT (/2/media/upload/initialize)
                (200, {}, {"data": {"processing_info": {"state": "pending", "check_after_secs": 1}}}),  # FINALIZE
                (200, {}, {"data": {"processing_info": {"state": "succeeded"}}}),  # STATUS
                (201, {}, {"data": {"id": "1888777666"}}),  # /2/tweets
            ]
            append_calls: list[tuple[str, bytes]] = []

            def fake_append(method, url, headers=None, data=None, **kwargs):
                append_calls.append((url, data))
                return 204, {}, b""

            with mock.patch.object(x, "http_json", side_effect=json_responses) as mock_json, mock.patch.object(
                x, "http_request", side_effect=fake_append
            ), mock.patch("time.sleep", return_value=None):
                tweet_id, tweet_url = x.publish_x_video(
                    video=video,
                    caption="Fresh 16:9 demo clip.",
                    env=env,
                    chunk_size=50,
                )

            self.assertEqual(tweet_id, "1888777666")
            self.assertEqual(tweet_url, "https://x.com/i/web/status/1888777666")
            self.assertEqual(len(append_calls), 2)
            self.assertEqual(append_calls[0][0], "https://api.x.com/2/media/upload/999888/append")
            self.assertIn(b'name="segment_index"\r\n\r\n0\r\n', append_calls[0][1])
            self.assertIn(b'name="segment_index"\r\n\r\n1\r\n', append_calls[1][1])
            self.assertEqual(mock_json.call_args_list[0].args[1], "https://api.x.com/2/media/upload/initialize")
            self.assertEqual(mock_json.call_args_list[1].args[1], "https://api.x.com/2/media/upload/999888/finalize")
            self.assertIn("https://api.x.com/2/media/upload?command=STATUS", mock_json.call_args_list[2].args[1])
            self.assertEqual(mock_json.call_args_list[3].args[1], "https://api.x.com/2/tweets")

    def test_oauth2_bearer_token_takes_precedence(self) -> None:
        header, secrets_tuple = x._build_x_auth_header(
            "POST",
            x.X_MEDIA_UPLOAD_INIT_URL,
            {"X_OAUTH2_ACCESS_TOKEN": "tok_oauth2_xyz"},
        )
        self.assertEqual(header, "Bearer tok_oauth2_xyz")
        self.assertEqual(secrets_tuple, ("tok_oauth2_xyz",))

    def test_processing_failure_raises_shortpost_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "bad.mp4"
            video_path.write_bytes(b"1234")
            video = VideoInfo(
                path=video_path,
                size_bytes=4,
                sha256="4" * 64,
                codec_name="h264",
                width=1920,
                height=1080,
                duration_seconds=5.0,
            )
            env = {
                "X_API_KEY": "ak",
                "X_API_SECRET": "as",
                "X_ACCESS_TOKEN": "at",
                "X_ACCESS_TOKEN_SECRET": "ats",
            }
            json_responses = [
                (200, {}, {"media_id_string": "555"}),
                (200, {}, {"processing_info": {"state": "failed", "error": {"message": "Invalid stream"}}}),
            ]
            with mock.patch.object(x, "http_json", side_effect=json_responses), mock.patch.object(
                x, "http_request", return_value=(204, {}, b"")
            ):
                with self.assertRaises(ShortpostError) as ctx:
                    x.publish_x_video(video, "Clip", env)
            self.assertIn("Invalid stream", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
