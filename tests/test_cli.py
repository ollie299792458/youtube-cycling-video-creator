import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cycling_video_creator.cli import main, parse_timestamp_str


class TestCLI(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.work_dir = Path(self.temp_dir.name)

        self.reports_dir = self.work_dir / "reports"
        self.videos_dir = self.work_dir / "videos"
        self.output_dir = self.work_dir / "output"

        self.reports_dir.mkdir()
        self.videos_dir.mkdir()
        self.output_dir.mkdir()

        # Create a mock report PDF containing reference 123456
        self.report_pdf = self.reports_dir / "Report_123456.pdf"
        self.report_pdf.write_bytes(b"%PDF-1.4 mock content DJI_0001.mp4 123456")

        # Create a small 3-second mock video clip named DJI_0001.mp4
        self.clip = self.videos_dir / "DJI_0001.mp4"
        cmd = [
            "ffmpeg", "-y",
            "-t", "3",
            "-f", "lavfi",
            "-i", "testsrc=size=640x360:rate=15",
            "-t", "3",
            "-f", "lavfi",
            "-i", "anullsrc=r=44100:cl=stereo",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            str(self.clip),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_parse_timestamp_str(self):
        self.assertEqual(parse_timestamp_str("45"), 45.0)
        self.assertEqual(parse_timestamp_str("01:30"), 90.0)
        self.assertEqual(parse_timestamp_str("01:02:03"), 3723.0)

    def test_cli_dry_run(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            ret = main([
                "123456",
                "--reports-dir", str(self.reports_dir),
                "--videos-dir", str(self.videos_dir),
                "--output-dir", str(self.output_dir),
                "--offline-fallback",
                "--dry-run",
            ])
        self.assertEqual(ret, 0)
        meta_json = self.output_dir / "123456_metadata.json"
        meta_txt = self.output_dir / "123456_youtube_details.txt"
        self.assertTrue(meta_json.exists())
        self.assertTrue(meta_txt.exists())

    def test_cli_full_assembly(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            ret = main([
                "123456",
                "--reports-dir", str(self.reports_dir),
                "--videos-dir", str(self.videos_dir),
                "--output-dir", str(self.output_dir),
                "--incident-time", "1.5",
                "--teaser-before", "0.5",
                "--teaser-after", "0.5",
                "--screen-duration", "1.0",
                "--offline-fallback",
            ])
        self.assertEqual(ret, 0)
        output_video = self.output_dir / "123456_completed.mp4"
        self.assertTrue(output_video.exists())
        self.assertGreater(output_video.stat().st_size, 0)
        short_video = self.output_dir / "123456_short.mp4"
        self.assertTrue(short_video.exists())
        self.assertGreater(short_video.stat().st_size, 0)

    def test_cli_no_short_skips_short_render(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            ret = main([
                "123456",
                "--reports-dir", str(self.reports_dir),
                "--videos-dir", str(self.videos_dir),
                "--output-dir", str(self.output_dir),
                "--incident-time", "1.5",
                "--teaser-before", "0.5",
                "--teaser-after", "0.5",
                "--screen-duration", "1.0",
                "--no-short",
                "--offline-fallback",
            ])
        self.assertEqual(ret, 0)
        self.assertTrue((self.output_dir / "123456_completed.mp4").exists())
        self.assertFalse((self.output_dir / "123456_short.mp4").exists())

    def test_cli_review_text_approve(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}), patch("builtins.input", side_effect=["a"]):
            ret = main([
                "123456",
                "--reports-dir", str(self.reports_dir),
                "--videos-dir", str(self.videos_dir),
                "--output-dir", str(self.output_dir),
                "--offline-fallback",
                "--review-text",
                "--dry-run",
            ])
        self.assertEqual(ret, 0)
        self.assertTrue((self.output_dir / "123456_metadata.json").exists())

    def test_cli_review_text_edit_slide_and_title(self):
        inputs = ["e", "Custom critical slide 1", "", "Custom Title", "a"]
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}), patch("builtins.input", side_effect=inputs):
            ret = main([
                "123456",
                "--reports-dir", str(self.reports_dir),
                "--videos-dir", str(self.videos_dir),
                "--output-dir", str(self.output_dir),
                "--offline-fallback",
                "--review-text",
                "--dry-run",
            ])
        self.assertEqual(ret, 0)
        meta = json.loads((self.output_dir / "123456_metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["explanation_screens"][0]["body_text"], "Custom critical slide 1")
        self.assertEqual(meta["suggested_youtube_title"], "Custom Title")

    def test_cli_review_text_quit(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}), patch("builtins.input", side_effect=["q"]):
            ret = main([
                "123456",
                "--reports-dir", str(self.reports_dir),
                "--videos-dir", str(self.videos_dir),
                "--output-dir", str(self.output_dir),
                "--offline-fallback",
                "--review-text",
            ])
        self.assertEqual(ret, 0)
        self.assertFalse((self.output_dir / "123456_metadata.json").exists())
        self.assertFalse((self.output_dir / "123456_completed.mp4").exists())

    def test_cli_clears_stale_thumbnail_sets_thumb_timestamp_and_calls_upload(self):
        stale_thumb = self.output_dir / "123456_thumbnail.jpg"
        stale_thumb.write_bytes(b"stale-thumb-bytes")

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}), patch(
            "cycling_video_creator.upload_cli.main", return_value=0
        ) as mock_upload_main:
            ret = main([
                "123456",
                "--reports-dir", str(self.reports_dir),
                "--videos-dir", str(self.videos_dir),
                "--output-dir", str(self.output_dir),
                "--incident-time", "1.5",
                "--teaser-before", "0.5",
                "--teaser-after", "0.5",
                "--screen-duration", "1.0",
                "--offline-fallback",
                "--upload",
                "--draft-only",
                "--delete-mp4-after-upload",
            ])

        self.assertEqual(ret, 0)
        self.assertFalse(stale_thumb.exists())
        meta = json.loads((self.output_dir / "123456_metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["incident_timestamp"], 1.5)
        self.assertEqual(meta["thumbnail_timestamp"], 1.5)
        mock_upload_main.assert_called_once()
        upload_args = mock_upload_main.call_args.args[0]
        self.assertEqual(upload_args[0], "123456")
        self.assertIn("--draft-only", upload_args)
        self.assertIn("--delete-mp4-after-upload", upload_args)

    def test_cli_unreported_video_needs_review_and_user_note_renders(self):
        unreported = self.videos_dir / "20261104_mystery.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y", "-t", "2",
                "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                "-t", "2", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                str(unreported),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Offline fallback queues for review without rendering MP4
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            ret = main([
                "--video", str(unreported),
                "--output-dir", str(self.output_dir),
                "--offline-fallback",
            ])
        self.assertEqual(ret, 0)
        meta_path = self.output_dir / "20261104_mystery_metadata.json"
        self.assertTrue(meta_path.is_file())
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        self.assertEqual(meta["review_status"], "needs_review")
        self.assertFalse((self.output_dir / "20261104_mystery_completed.mp4").exists())

        # Providing --user-note approves and renders MP4
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            ret2 = main([
                "--video", str(unreported),
                "--output-dir", str(self.output_dir),
                "--user-note", "Driver squeezed past at pinch point",
                "--incident-time", "1.0",
                "--teaser-before", "0.5",
                "--teaser-after", "0.5",
                "--screen-duration", "0.5",
                "--offline-fallback",
            ])
        self.assertEqual(ret2, 0)
        self.assertTrue((self.output_dir / "20261104_mystery_completed.mp4").is_file())


if __name__ == "__main__":
    unittest.main()
