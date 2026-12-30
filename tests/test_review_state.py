import json
import tempfile
import unittest
from pathlib import Path

from cycling_video_creator.review_state import (
    is_clip_skipped,
    load_review_state,
    restore_missing_metadata_from_review_state,
    upsert_review_record,
)


class TestReviewState(unittest.TestCase):
    def test_upsert_and_restore_metadata_after_output_wipe(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            backup_file = work / "CloudSyncBackups" / "video_review_state.json"
            output_dir = work / "output"
            videos_dir = work / "videos"
            videos_dir.mkdir()
            clip_path = videos_dir / "20250615_0830_close_pass.mp4"
            clip_path.write_bytes(b"dummy")

            meta = {
                "report_reference": "20250615_0830_close_pass",
                "source_type": "manual_review",
                "review_status": "approved",
                "source_video": str(clip_path),
                "incident_date": "2025-06-15 08:30",
                "vehicle_registration": "AB12 CDE",
                "video_filenames": [clip_path.name],
                "incident_timestamp": 42.5,
                "incident_timestamp_seconds": 42.5,
                "thumbnail_timestamp": 44.0,
                "explanation_screens": [
                    {"heading": "", "body_text": "AB12 CDE squeezed past well under 1.5m."}
                ],
                "suggested_youtube_title": "Close Pass - AB12 CDE",
                "suggested_youtube_description": "Recorded in June 2025.",
                "inference": {
                    "confidence_score": 0.9,
                    "confidence_level": "high",
                    "incident_category": "close_pass",
                    "inferred_summary": "Close pass",
                    "uncertainty_reasons": [],
                    "candidate_timestamps": [],
                    "user_notes": "Squeezed past before pinch point",
                },
            }

            upsert_review_record(backup_file, "20250615_0830_close_pass", meta)
            upsert_review_record(
                backup_file,
                "skipped_clip",
                {"report_reference": "skipped_clip", "review_status": "skipped"},
            )

            state = load_review_state(backup_file)
            self.assertTrue(is_clip_skipped(state, "skipped_clip"))
            self.assertFalse(is_clip_skipped(state, "20250615_0830_close_pass"))

            restored_count = restore_missing_metadata_from_review_state(state, output_dir, videos_dir)
            self.assertEqual(restored_count, 2)

            restored_meta = json.loads(
                (output_dir / "20250615_0830_close_pass_metadata.json").read_text(encoding="utf-8")
            )
            self.assertEqual(restored_meta["review_status"], "approved")
            self.assertEqual(restored_meta["vehicle_registration"], "AB12 CDE")
            self.assertEqual(restored_meta["incident_timestamp"], 42.5)
            self.assertEqual(restored_meta["inference"]["user_notes"], "Squeezed past before pinch point")


if __name__ == "__main__":
    unittest.main()
