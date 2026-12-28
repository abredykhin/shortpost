"""Unit tests for chunk math, multipart encoding, and HTTP error redaction."""

from __future__ import annotations

import io
import unittest
import urllib.error
import urllib.request
from unittest import mock

from shortpost import http
from shortpost.config import ShortpostError


class TestHttpHelpers(unittest.TestCase):
    def test_chunk_range_boundaries(self) -> None:
        chunk = 4 * 1024 * 1024
        self.assertEqual(http.compute_chunk_ranges(chunk, chunk), [(0, 0, chunk)])
        self.assertEqual(
            http.compute_chunk_ranges(chunk + 1, chunk),
            [(0, 0, chunk), (1, chunk, 1)],
        )
        self.assertEqual(http.compute_chunk_ranges(1234, chunk), [(0, 0, 1234)])
        total = 10_500_000
        ranges = http.compute_chunk_ranges(total, chunk)
        self.assertEqual(len(ranges), 3)
        self.assertEqual(sum(length for _, _, length in ranges), total)
        self.assertEqual([offset for _, offset, _ in ranges], [0, chunk, 2 * chunk])

        with self.assertRaises(ValueError):
            http.compute_chunk_ranges(0, 1024)
        with self.assertRaises(ValueError):
            http.compute_chunk_ranges(1024, 0)

    def test_multipart_encoding(self) -> None:
        ctype, body = http.encode_multipart_form_data(
            fields=[("command", "APPEND"), ("media_id", "999"), ("segment_index", "0")],
            files=[("media", "chunk_0.mp4", b"\x00\x01\x02MP4", "application/octet-stream")],
            boundary="TESTBOUNDARY",
        )
        self.assertEqual(ctype, "multipart/form-data; boundary=TESTBOUNDARY")
        self.assertIn(b'name="command"\r\n\r\nAPPEND\r\n', body)
        self.assertIn(b'name="media"; filename="chunk_0.mp4"', body)
        self.assertIn(b"\x00\x01\x02MP4", body)
        self.assertTrue(body.endswith(b"--TESTBOUNDARY--\r\n"))

    def test_http_error_redacts_secrets(self) -> None:
        secret = "SUPER_SECRET_TOKEN_XYZ"
        err = urllib.error.HTTPError(
            url="https://api.example.com/v1/upload?token=" + secret,
            code=401,
            msg="Unauthorized",
            hdrs=None,
            fp=io.BytesIO(f"Invalid token {secret}".encode("utf-8")),
        )
        with mock.patch.object(urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(ShortpostError) as ctx:
                http.http_request(
                    "POST",
                    "https://api.example.com/v1/upload?token=" + secret,
                    extra_secrets=(secret,),
                )
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("[REDACTED]", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
