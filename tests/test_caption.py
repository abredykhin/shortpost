"""Unit tests for caption linting, X t.co 280-char weighting, and preflight validation."""

from __future__ import annotations

import unittest
from pathlib import Path

from shortpost import caption
from shortpost.config import ShortpostError
from shortpost.probe import VideoInfo


class TestCaptionValidation(unittest.TestCase):
    def _sample_video(self, width: int = 1920, height: int = 1080) -> VideoInfo:
        return VideoInfo(
            path=Path("demo.mp4"),
            size_bytes=500_000,
            sha256="0" * 64,
            codec_name="h264",
            width=width,
            height=height,
            duration_seconds=12.0,
        )

    def test_x_weighted_length_tco_url_rule(self) -> None:
        long_url = "https://example.com/posts/zero-dependency-short-form-video-publishing-cli-guide"
        # 256 ASCII + 1 space + 23 (t.co) = 280 exact
        caption_ok = ("a" * 256) + " " + long_url
        self.assertEqual(caption.x_weighted_length(caption_ok), 280)
        rep_ok = caption.validate_publish_preflight(self._sample_video(), ["x"], caption_ok)
        self.assertEqual(rep_ok.errors, [])

        # 257 ASCII + 1 space + 23 (t.co) = 281 -> blocking error
        caption_bad = ("a" * 257) + " " + long_url
        self.assertEqual(caption.x_weighted_length(caption_bad), 281)
        rep_bad = caption.validate_publish_preflight(self._sample_video(), ["x"], caption_bad)
        self.assertTrue(any("exceeds 280 chars" in e for e in rep_bad.errors))

        # Short URL still counts as 23 chars; trailing punctuation counts as 1
        self.assertEqual(caption.x_weighted_length("Try https://x.co."), 28)

    def test_x_weighted_length_cjk_and_emoji_weight_two(self) -> None:
        # CJK characters and emoji each count as weight 2
        self.assertEqual(caption.x_weighted_length("hi \u65e5\u672c"), 3 + 4)

    def test_em_dash_url_hashtag_and_yt_title_checks(self) -> None:
        video = self._sample_video(width=1080, height=1920)
        tags = " ".join(f"#tag{i}" for i in range(11))
        text = f"Fast CLI \u2014 try https://example.com now\n\n\n{tags}"
        overlong_title = "T" * 101
        report = caption.validate_publish_preflight(
            video, ["instagram", "youtube"], text, youtube_title=overlong_title
        )
        self.assertTrue(any("em dash" in w for w in report.warnings))
        self.assertTrue(any("Instagram Reels captions" in w for w in report.warnings))
        self.assertTrue(any("YouTube Shorts descriptions" in w for w in report.warnings))
        self.assertTrue(any("hashtags" in w for w in report.warnings))
        self.assertTrue(any("consecutive blank lines" in w for w in report.warnings))
        self.assertTrue(any("YouTube title exceeds 100 chars" in e for e in report.errors))

    def test_youtube_title_resolution_and_shorts_tag(self) -> None:
        t1 = caption.resolve_youtube_title("Body", "Demo Clip", Path("x.mp4"), append_shorts_tag=False)
        self.assertEqual(t1, "Demo Clip")
        t2 = caption.resolve_youtube_title("Body", "Demo Clip", Path("x.mp4"), append_shorts_tag=True)
        self.assertEqual(t2, "Demo Clip #Shorts")
        t3 = caption.resolve_youtube_title("Body", "Demo #shorts", Path("x.mp4"), append_shorts_tag=True)
        self.assertEqual(t3, "Demo #shorts")
        with self.assertRaises(ShortpostError):
            caption.resolve_youtube_title("Body", "A" * 98, Path("x.mp4"), append_shorts_tag=True)

    def test_video_url_and_publish_at_checks(self) -> None:
        video = self._sample_video(width=1080, height=1920)
        rep = caption.validate_publish_preflight(
            video,
            ["instagram", "youtube"],
            "Clean clip",
            youtube_title="Clean clip",
            video_url="http://insecure.example.com/clip.mp4",
            publish_at="not-a-timestamp",
        )
        self.assertTrue(any("--video-url must start with https://" in e for e in rep.errors))
        self.assertTrue(any("Invalid --publish-at" in e for e in rep.errors))
        self.assertTrue(any("--publish-at is only applied to YouTube" in w for w in rep.warnings))


if __name__ == "__main__":
    unittest.main()
