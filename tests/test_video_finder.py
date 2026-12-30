import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cycling_video_creator import video_finder
from cycling_video_creator.video_finder import (
    clear_video_index_cache,
    find_all_matching_videos,
    find_video_file,
    sanitize_filename_candidate,
)


class TestVideoFinder(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.videos_dir = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_sanitize_candidate(self):
        self.assertEqual(sanitize_filename_candidate("'DJI_0001.MP4'"), "DJI_0001.MP4")
        self.assertEqual(sanitize_filename_candidate(' "clip1.mov", '), "clip1.mov")
        self.assertEqual(
            sanitize_filename_candidate("EX/1 20250615_0830_close_pass_AB12 CDE.mp4"),
            "20250615_0830_close_pass_AB12 CDE.mp4",
        )

    def test_find_with_exhibit_prefix_and_spaces(self):
        video = self.videos_dir / "20250615_0830_close_pass_AB12 CDE.mp4"
        video.touch()

        found = find_video_file(self.videos_dir, "EX/1 20250615_0830_close_pass_AB12 CDE.mp4")
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "20250615_0830_close_pass_AB12 CDE.mp4")

    def test_find_exact_and_case_insensitive(self):
        video = self.videos_dir / "DJI_0042.MP4"
        video.touch()

        found = find_video_file(self.videos_dir, "dji_0042.mp4")
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "DJI_0042.MP4")

    def test_find_without_extension(self):
        video = self.videos_dir / "GOPRO_9901.mov"
        video.touch()

        found = find_video_file(self.videos_dir, "GOPRO_9901")
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "GOPRO_9901.mov")

    def test_find_all_matching(self):
        (self.videos_dir / "clip_front.mp4").touch()
        (self.videos_dir / "clip_rear.mp4").touch()

        results = find_all_matching_videos(
            self.videos_dir, ["clip_front.mp4", "clip_rear.mp4", "nonexistent.mp4"]
        )
        self.assertEqual(len(results), 2)
        names = {p.name for p in results}
        self.assertEqual(names, {"clip_front.mp4", "clip_rear.mp4"})

    def test_video_index_cache_avoids_repeated_rglob(self):
        clear_video_index_cache()
        sub = self.videos_dir / "to_upload"
        sub.mkdir()
        clip_a = sub / "clip_a.mp4"
        clip_b = sub / "clip_b.mp4"
        clip_a.touch()
        clip_b.touch()

        with patch.object(video_finder, "_list_videos", wraps=video_finder._list_videos) as spy_list:
            found_a = find_video_file(self.videos_dir, "clip_a.mp4")
            found_b = find_video_file(self.videos_dir, "clip_b.mp4")
            found_missing = find_video_file(self.videos_dir, "missing_clip.mp4")

        self.assertEqual(found_a, clip_a)
        self.assertEqual(found_b, clip_b)
        self.assertIsNone(found_missing)
        self.assertEqual(spy_list.call_count, 1)

    def test_substring_match_skips_conflicting_plate(self):
        clear_video_index_cache()
        wrong_plate_clip = self.videos_dir / "20250310_am_phone_use_clip_2_CD34 EFG.mp4"
        wrong_plate_clip.touch()

        # Without expected_reg, unique substring matches
        self.assertEqual(
            find_video_file(self.videos_dir, "20250310_am_phone_use_clip.mp4", use_cache=False),
            wrong_plate_clip,
        )
        # With conflicting expected_reg XY99 ZZZ, it must NOT match CD34 EFG's clip
        self.assertIsNone(
            find_video_file(
                self.videos_dir,
                "20250310_am_phone_use_clip.mp4",
                use_cache=False,
                expected_reg="XY99 ZZZ",
            )
        )
        # With matching expected_reg CD34 EFG, it matches cleanly
        self.assertEqual(
            find_video_file(
                self.videos_dir,
                "20250310_am_phone_use_clip.mp4",
                use_cache=False,
                expected_reg="CD34 EFG",
            ),
            wrong_plate_clip,
        )


if __name__ == "__main__":
    unittest.main()
