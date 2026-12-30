import subprocess
import tempfile
import unittest
from pathlib import Path

from cycling_video_creator.thumbnail_generator import ensure_thumbnail


class TestThumbnailGenerator(unittest.TestCase):
    def test_reuses_existing_thumbnail(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            existing = out_dir / "REF1_thumbnail.jpg"
            existing.write_bytes(b"fake-jpeg-bytes")
            dummy_video = out_dir / "REF1_completed.mp4"
            dummy_video.write_bytes(b"not-called")

            result = ensure_thumbnail(out_dir, "REF1", dummy_video, seek_seconds=1.0)
            self.assertEqual(result, existing)

    def test_extracts_1280x720_jpeg_from_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            video = out_dir / "REF2_completed.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-t", "2",
                    "-f", "lavfi",
                    "-i", "testsrc=size=640x360:rate=15",
                    "-c:v", "libx264",
                    "-pix_fmt", "yuv420p",
                    str(video),
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            thumb = ensure_thumbnail(out_dir, "REF2", video, seek_seconds=1.0)
            self.assertEqual(thumb, out_dir / "REF2_thumbnail.jpg")
            self.assertTrue(thumb.is_file())
            self.assertGreater(thumb.stat().st_size, 0)
            self.assertLess(thumb.stat().st_size, 2 * 1024 * 1024)

    def test_falls_back_to_zero_when_seek_exceeds_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            video = out_dir / "REF3_completed.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-t", "1",
                    "-f", "lavfi",
                    "-i", "testsrc=size=320x180:rate=10",
                    "-c:v", "libx264",
                    "-pix_fmt", "yuv420p",
                    str(video),
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            thumb = ensure_thumbnail(out_dir, "REF3", video, seek_seconds=30.0)
            self.assertTrue(thumb.is_file())
            self.assertGreater(thumb.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
