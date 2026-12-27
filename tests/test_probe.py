"""Unit tests for ffprobe output parsing and platform video validation."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from shortpost import probe
from shortpost.config import ShortpostError


class TestProbe(unittest.TestCase):
    def _make_probe_json(
        self,
        codec: str = "h264",
        width: int = 1080,
        height: int = 1920,
        duration: str = "15.0",
        rotate: str | None = None,
        side_rotation: int | None = None,
        format_name: str = "mov,mp4,m4a,3gp,3g2,mj2",
    ) -> str:
        stream: dict = {
            "codec_type": "video",
            "codec_name": codec,
            "width": width,
            "height": height,
            "duration": duration,
        }
        if rotate is not None:
            stream["tags"] = {"rotate": rotate}
        if side_rotation is not None:
            stream["side_data_list"] = [{"side_data_type": "Display Matrix", "rotation": side_rotation}]
        return json.dumps(
            {
                "streams": [stream, {"codec_type": "audio", "codec_name": "aac"}],
                "format": {"duration": duration, "format_name": format_name},
            }
        )

    def test_rotation_tags_and_display_matrix_swap_dimensions(self) -> None:
        raw_tag = self._make_probe_json(width=1920, height=1080, rotate="90")
        info_tag = probe.parse_ffprobe_output(raw_tag, Path("clip.mp4"), 1000, "abc123")
        self.assertEqual((info_tag.width, info_tag.height), (1080, 1920))
        self.assertEqual(info_tag.aspect_label, "9:16")
        self.assertEqual(info_tag.audio_codec, "aac")

        raw_side = self._make_probe_json(width=1920, height=1080, side_rotation=-90)
        info_side = probe.parse_ffprobe_output(raw_side, Path("clip2.mp4"), 1000, "def456")
        self.assertEqual((info_side.width, info_side.height), (1080, 1920))
        self.assertEqual(info_side.aspect_label, "9:16")

    def test_unsupported_codec_and_missing_video_stream(self) -> None:
        raw_vp9 = self._make_probe_json(codec="vp9", width=1080, height=1920, duration="12.0")
        info = probe.parse_ffprobe_output(raw_vp9, Path("clip.mp4"), 1000, "abc")
        errors, _, _ = probe.validate_video_for_platforms(info, ["instagram"])
        self.assertTrue(any("Unsupported video codec" in e for e in errors))

        with self.assertRaises(ShortpostError):
            probe.parse_ffprobe_output(json.dumps({"streams": []}), Path("empty.mp4"), 100, "abc")

    def test_aspect_ratio_duration_and_container_warnings(self) -> None:
        raw = self._make_probe_json(
            codec="h264", width=1920, height=1080, duration="95.0", format_name="matroska,webm"
        )
        info = probe.parse_ffprobe_output(raw, Path("wide.mkv"), 1000, "abc")
        errors, warnings, _ = probe.validate_video_for_platforms(info, ["instagram", "youtube"])
        self.assertEqual(errors, [])
        self.assertTrue(any("not MP4/MOV" in w for w in warnings))
        self.assertTrue(any("instagram: video is 16:9" in w for w in warnings))
        self.assertTrue(any("youtube: video is 16:9" in w for w in warnings))
        self.assertTrue(any("youtube: duration 95.0s" in w for w in warnings))
        self.assertTrue(any("instagram: duration 95.0s" in w for w in warnings))

        raw_tall = self._make_probe_json(codec="hevc", width=1080, height=1920, duration="145.0")
        info_tall = probe.parse_ffprobe_output(raw_tall, Path("tall.mp4"), 1000, "abc")
        errors_x, warnings_x, _ = probe.validate_video_for_platforms(info_tall, ["x"])
        self.assertEqual(errors_x, [])
        self.assertTrue(any("x: video is portrait 9:16" in w for w in warnings_x))
        self.assertTrue(any("x: duration 145.0s" in w for w in warnings_x))

    def test_youtube_shorts_auto_classification_note(self) -> None:
        raw = self._make_probe_json(codec="h264", width=1080, height=1920, duration="45.0")
        info = probe.parse_ffprobe_output(raw, Path("short.mp4"), 1000, "abc")
        errors, warnings, notes = probe.validate_video_for_platforms(info, ["youtube"])
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        self.assertTrue(any("automatically classifies it as a Short" in n for n in notes))


if __name__ == "__main__":
    unittest.main()
