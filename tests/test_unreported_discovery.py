import json
import tempfile
import unittest
from pathlib import Path

from cycling_video_creator.video_finder import (
    clear_video_index_cache,
    collect_reported_video_names,
    derive_clip_id,
    discover_unreported_videos,
)


class TestUnreportedDiscovery(unittest.TestCase):
    def tearDown(self):
        clear_video_index_cache()

    def test_excludes_videos_referenced_in_reports_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            reports_dir = work / "reports"
            videos_dir = work / "videos"
            output_dir = work / "output"
            reports_dir.mkdir()
            (videos_dir / "2026").mkdir(parents=True)
            output_dir.mkdir()

            # PDF references EX/1 20250601_reported.mp4
            (reports_dir / "FormSubmission-966VE.pdf").write_bytes(
                b"Evidence\nEX/1 20250601_reported.mp4\n"
            )
            (videos_dir / "2026" / "20250601_reported.mp4").write_bytes(b"v1")

            # Metadata JSON references 20250602_meta_reported.mp4
            (output_dir / "966-1-26_metadata.json").write_text(
                json.dumps({
                    "report_reference": "966-1-26",
                    "source_type": "police_report",
                    "source_video": str(videos_dir / "2026" / "20250602_meta_reported.mp4"),
                    "video_filenames": ["20250602_meta_reported.mp4"],
                }),
                encoding="utf-8",
            )
            (videos_dir / "2026" / "20250602_meta_reported.mp4").write_bytes(b"v2")

            # Unreported clip
            unreported = videos_dir / "2026" / "20250603_unreported clip.mp4"
            unreported.write_bytes(b"v3")

            reported = collect_reported_video_names(reports_dir=reports_dir, output_dir=output_dir)
            self.assertIn("20250601_reported.mp4", reported)
            self.assertIn("20250602_meta_reported.mp4", reported)

            found = discover_unreported_videos(
                videos_dir=videos_dir,
                reports_dir=reports_dir,
                output_dir=output_dir,
                use_cache=False,
            )
            self.assertEqual(len(found), 1)
            clip_id, path = found[0]
            self.assertEqual(clip_id, "20250603_unreported_clip")
            self.assertEqual(path, unreported)

    def test_derive_clip_id_collision_safety(self):
        existing = {"same_name"}
        p = Path("/tmp/subdir/same_name.mp4")
        cid = derive_clip_id(p, existing_ids=existing)
        self.assertTrue(cid.startswith("same_name_"))
        self.assertNotEqual(cid, "same_name")


if __name__ == "__main__":
    unittest.main()
