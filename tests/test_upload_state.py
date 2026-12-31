import tempfile
import unittest
from pathlib import Path

from cycling_video_creator.upload_state import (
    get_occupied_publish_times,
    is_short_uploaded,
    is_uploaded,
    load_upload_state,
    record_short_upload,
    record_upload,
    save_upload_state,
    seed_upload,
)


class TestUploadState(unittest.TestCase):
    def test_seed_and_load_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "Backups" / "youtube_upload_state.json"
            self.assertEqual(load_upload_state(state_file), {})

            entry = seed_upload(
                state_file=state_file,
                report_ref="966-00001-25-0101-VE",
                published_at="2026-12-02T18:00:00Z",
                video_id="abc123",
                title="Test Video",
            )
            self.assertTrue(entry["seeded"])
            self.assertEqual(entry["publish_at"], "2026-12-02T18:00:00Z")
            self.assertEqual(entry["studio_editor_url"], "https://studio.youtube.com/video/abc123/editor")

            loaded = load_upload_state(state_file)
            self.assertTrue(is_uploaded(loaded, "966-00001-25-0101-VE"))
            self.assertFalse(is_uploaded(loaded, "966-00099-25-0101-VE"))
            self.assertFalse(is_short_uploaded(loaded, "966-00001-25-0101-VE"))
            self.assertEqual(get_occupied_publish_times(loaded), ["2026-12-02T18:00:00Z"])

            short_entry = record_short_upload(
                state=loaded,
                report_ref="966-00001-25-0101-VE",
                video_id="short999",
                title="Test Video",
                publish_at="2026-12-03T18:00:00Z",
                thumbnail_uploaded=False,
            )
            save_upload_state(state_file, loaded)
            reloaded = load_upload_state(state_file)
            self.assertTrue(is_short_uploaded(reloaded, "966-00001-25-0101-VE"))
            self.assertEqual(short_entry["youtube_url"], "https://youtube.com/shorts/short999")
            # Short publish_at must not occupy the regular-video schedule list
            self.assertEqual(get_occupied_publish_times(reloaded), ["2026-12-02T18:00:00Z"])

            # Updating regular video via record_upload must preserve nested short record
            record_upload(
                state=reloaded,
                report_ref="966-00001-25-0101-VE",
                video_id="abc123_v2",
                title="Test Video v2",
                publish_at="2026-12-02T18:00:00Z",
            )
            self.assertTrue(is_short_uploaded(reloaded, "966-00001-25-0101-VE"))
            self.assertEqual(reloaded["966-00001-25-0101-VE"]["short"]["video_id"], "short999")


if __name__ == "__main__":
    unittest.main()
