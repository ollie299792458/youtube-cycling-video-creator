import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from cycling_video_creator.config import AppConfig, ShortsSettings, YouTubeSettings
from cycling_video_creator.upload_cli import main as upload_cli_main
from cycling_video_creator.upload_state import (
    is_short_uploaded,
    load_upload_state,
    record_short_upload,
    save_upload_state,
    seed_upload,
)
from cycling_video_creator.youtube_uploader import (
    compute_short_publish_at,
    discover_upload_queue,
    format_short_description,
    format_youtube_description,
    format_youtube_title,
    update_uploaded_metadata,
    upload_queued_videos,
)


def _make_fake_googleapiclient():
    http_mod = types.ModuleType("googleapiclient.http")

    class FakeMediaFileUpload:
        def __init__(self, filename, mimetype=None, chunksize=-1, resumable=False):
            self.filename = filename
            self.mimetype = mimetype
            self.chunksize = chunksize
            self.resumable = resumable

    http_mod.MediaFileUpload = FakeMediaFileUpload
    pkg_mod = types.ModuleType("googleapiclient")
    pkg_mod.http = http_mod
    return {"googleapiclient": pkg_mod, "googleapiclient.http": http_mod}


class TestYouTubeUploader(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.work_dir = Path(self.temp_dir.name)
        self.output_dir = self.work_dir / "output"
        self.output_dir.mkdir()
        self.state_file = self.work_dir / "Backups" / "youtube_upload_state.json"

    def tearDown(self):
        self.temp_dir.cleanup()

    def _add_rendered_video(self, ref: str, incident_date: str, title: str = "Test Incident"):
        mp4 = self.output_dir / f"{ref}_completed.mp4"
        mp4.write_bytes(b"fake-mp4-data")
        thumb = self.output_dir / f"{ref}_thumbnail.jpg"
        thumb.write_bytes(b"fake-jpg-data")
        meta = {
            "report_reference": ref,
            "incident_date": incident_date,
            "suggested_youtube_title": title,
            "suggested_youtube_description": f"Description for {ref}",
        }
        (self.output_dir / f"{ref}_metadata.json").write_text(json.dumps(meta), encoding="utf-8")

    def test_oldest_to_newest_ordering_and_skip_seeded(self):
        self._add_rendered_video("REF-NEW", "15/10/2026 08:30", "Newer")
        self._add_rendered_video("REF-OLD", "02/09/2026 17:15", "Older")
        self._add_rendered_video("REF-TODAY", "05/10/2026 18:30", "Seeded Today")

        seed_upload(
            state_file=self.state_file,
            report_ref="REF-TODAY",
            published_at="2026-12-02T18:00:00Z",
        )
        state = load_upload_state(self.state_file)
        queue = discover_upload_queue(self.output_dir, state)
        self.assertEqual([q.report_ref for q in queue], ["REF-OLD", "REF-NEW"])

    def test_title_clamped_to_100_chars(self):
        long_title = "A" * 120
        clamped = format_youtube_title(long_title, "REF-1")
        self.assertLessEqual(len(clamped), 100)
        self.assertTrue(clamped.endswith("..."))

    def test_title_does_not_append_month_or_year(self):
        dt = datetime(2021, 8, 16, 9, 10, tzinfo=timezone.utc)
        self.assertEqual(
            format_youtube_title("Red Bus Left Hooks Cyclist", "REF-1", incident_dt=dt),
            "Red Bus Left Hooks Cyclist",
        )
        long_title = "B" * 110
        clamped = format_youtube_title(long_title, "REF-1", incident_dt=dt)
        self.assertLessEqual(len(clamped), 100)
        self.assertTrue(clamped.endswith("..."))

    def test_dry_run_schedules_daily_from_tomorrow(self):
        self._add_rendered_video("REF-OLD", "01/09/2026 09:00", "Oldest")
        self._add_rendered_video("REF-NEW", "10/09/2026 09:00", "Newest")
        seed_upload(
            state_file=self.state_file,
            report_ref="REF-TODAY",
            published_at="2026-12-02T18:00:00Z",
        )

        cfg = AppConfig(
            output_dir=self.output_dir,
            youtube=YouTubeSettings(state_file=self.state_file),
        )
        now = datetime(2026, 12, 2, 19, 50, tzinfo=timezone.utc)
        summary = upload_queued_videos(cfg=cfg, dry_run=True, now=now)

        self.assertEqual(summary["total_queued"], 2)
        self.assertEqual(
            [(i["report_ref"], i["publish_at"]) for i in summary["items"]],
            [
                ("REF-OLD", "2026-12-04T18:00:00Z"),
                ("REF-NEW", "2026-12-06T18:00:00Z"),
            ],
        )

    def test_upload_persists_state_and_deletes_mp4_when_requested(self):
        self._add_rendered_video("REF-1", "01/09/2026 09:00", "Close Pass 1")
        self._add_rendered_video("REF-2", "02/09/2026 09:00", "Close Pass 2")

        cfg = AppConfig(
            output_dir=self.output_dir,
            youtube=YouTubeSettings(state_file=self.state_file, max_uploads_per_run=1),
        )

        fake_insert_req = MagicMock()
        fake_insert_req.next_chunk.return_value = (None, {"id": "yt_vid_001"})
        fake_thumb_req = MagicMock()
        fake_thumb_req.execute.return_value = {}

        fake_service = MagicMock()
        fake_service.videos.return_value.insert.return_value = fake_insert_req
        fake_service.thumbnails.return_value.set.return_value = fake_thumb_req

        now = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
        with patch.dict(sys.modules, _make_fake_googleapiclient()):
            summary = upload_queued_videos(
                cfg=cfg,
                service=fake_service,
                delete_mp4_after_upload=True,
                now=now,
            )

        self.assertEqual(summary["uploaded"], 1)
        self.assertEqual(summary["failed"], 0)
        self.assertFalse((self.output_dir / "REF-1_completed.mp4").exists())
        self.assertTrue((self.output_dir / "REF-2_completed.mp4").exists())

        state = load_upload_state(self.state_file)
        self.assertEqual(state["REF-1"]["video_id"], "yt_vid_001")
        self.assertTrue(state["REF-1"]["thumbnail_uploaded"])
        self.assertFalse(state["REF-1"]["end_screen_applied"])

        meta = json.loads((self.output_dir / "REF-1_metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["youtube"]["video_id"], "yt_vid_001")

    def test_quota_exceeded_stops_gracefully(self):
        self._add_rendered_video("REF-1", "01/09/2026 09:00", "Close Pass 1")

        class FakeQuotaErr(Exception):
            resp = type("Resp", (), {"status": 403})()
            content = b"quotaExceeded"

        fake_insert_req = MagicMock()
        fake_insert_req.next_chunk.side_effect = FakeQuotaErr("quotaExceeded")
        fake_service = MagicMock()
        fake_service.videos.return_value.insert.return_value = fake_insert_req

        cfg = AppConfig(
            output_dir=self.output_dir,
            youtube=YouTubeSettings(state_file=self.state_file),
        )
        with patch.dict(sys.modules, _make_fake_googleapiclient()):
            summary = upload_queued_videos(cfg=cfg, service=fake_service)

        self.assertTrue(summary["quota_stopped"])
        self.assertEqual(summary["uploaded"], 0)

    def test_upload_cli_seed_and_dry_run(self):
        self._add_rendered_video("REF-A", "01/09/2026 09:00", "Incident A")
        ret_seed = upload_cli_main([
            "--seed", "REF-SEEDED",
            "--published-at", "2026-12-02T18:00:00Z",
            "--state-file", str(self.state_file),
        ])
        self.assertEqual(ret_seed, 0)

        ret_dry = upload_cli_main([
            "--output-dir", str(self.output_dir),
            "--state-file", str(self.state_file),
            "--dry-run",
        ])
        self.assertEqual(ret_dry, 0)

    def test_failed_upload_does_not_consume_schedule_slot(self):
        self._add_rendered_video("REF-1", "01/09/2026 09:00", "Fail First")
        self._add_rendered_video("REF-2", "02/09/2026 09:00", "Succeed Second")

        req_fail = MagicMock()
        req_fail.next_chunk.side_effect = RuntimeError("corrupt file")
        req_ok = MagicMock()
        req_ok.next_chunk.return_value = (None, {"id": "yt_vid_002"})
        fake_thumb_req = MagicMock()
        fake_thumb_req.execute.return_value = {}

        fake_service = MagicMock()
        fake_service.videos.return_value.insert.side_effect = [req_fail, req_ok]
        fake_service.thumbnails.return_value.set.return_value = fake_thumb_req

        cfg = AppConfig(
            output_dir=self.output_dir,
            youtube=YouTubeSettings(state_file=self.state_file, max_uploads_per_run=5),
        )
        now = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
        with patch.dict(sys.modules, _make_fake_googleapiclient()):
            summary = upload_queued_videos(cfg=cfg, service=fake_service, now=now)

        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["uploaded"], 1)
        state = load_upload_state(self.state_file)
        # REF-2 should get Dec 2 (not Dec 3) since REF-1 failed!
        self.assertEqual(state["REF-2"]["publish_at"], "2026-12-02T18:00:00Z")

    def test_explicit_publish_at_rejects_multiple_videos(self):
        self._add_rendered_video("REF-1", "01/09/2026 09:00", "Video 1")
        self._add_rendered_video("REF-2", "02/09/2026 09:00", "Video 2")

        cfg = AppConfig(
            output_dir=self.output_dir,
            youtube=YouTubeSettings(state_file=self.state_file),
        )
        with self.assertRaises(ValueError):
            upload_queued_videos(
                cfg=cfg,
                explicit_publish_at="2026-12-10T18:00:00Z",
                dry_run=True,
            )

    def test_thumbnail_403_warns_without_failing_upload_and_draft_omits_publish_at(self):
        self._add_rendered_video("REF-1", "01/09/2026 09:00", "Bad <Angle> Title")

        class FakeForbidden(Exception):
            resp = type("Resp", (), {"status": 403})()
            content = b"forbidden"

        fake_insert_req = MagicMock()
        fake_insert_req.next_chunk.return_value = (None, {"id": "yt_draft_1"})
        fake_thumb_req = MagicMock()
        fake_thumb_req.execute.side_effect = FakeForbidden("phone verification required")

        fake_service = MagicMock()
        fake_service.videos.return_value.insert.return_value = fake_insert_req
        fake_service.thumbnails.return_value.set.return_value = fake_thumb_req

        cfg = AppConfig(
            output_dir=self.output_dir,
            youtube=YouTubeSettings(state_file=self.state_file),
        )
        with patch.dict(sys.modules, _make_fake_googleapiclient()):
            summary = upload_queued_videos(cfg=cfg, service=fake_service, draft_only=True)

        self.assertEqual(summary["uploaded"], 1)
        insert_body = fake_service.videos.return_value.insert.call_args.kwargs["body"]
        self.assertNotIn("publishAt", insert_body["status"])
        self.assertEqual(insert_body["snippet"]["title"], "Bad Angle Title")

        state = load_upload_state(self.state_file)
        self.assertFalse(state["REF-1"]["thumbnail_uploaded"])
        self.assertIsNone(state["REF-1"]["publish_at"])

    def test_description_appends_month_and_year_without_duplicating(self):
        from cycling_video_creator.youtube_uploader import format_youtube_description

        dt = datetime(2021, 10, 15, 9, 45, tzinfo=timezone.utc)
        desc = format_youtube_description("Car turned across the cycle lane.", footer="Cycling footage.", incident_dt=dt)
        self.assertEqual(
            desc,
            "Car turned across the cycle lane.\n\nRecorded in October 2021.\n\nCycling footage.",
        )

        # Already mentions October 2021 -> do not duplicate
        already = format_youtube_description("Recorded in October 2021 on Main Street.", incident_dt=dt)
        self.assertEqual(already, "Recorded in October 2021 on Main Street.")

    def test_plate_variations_and_description_suffix(self):
        from cycling_video_creator.youtube_uploader import (
            format_youtube_description,
            generate_plate_variations,
        )

        self.assertEqual(generate_plate_variations("CD34 EFG"), ["CD34 EFG", "CD34EFG"])
        self.assertEqual(
            generate_plate_variations("AB10 OXY"),
            [
                "AB10 0XY",
                "AB10 OXY",
                "AB1O 0XY",
                "AB1O OXY",
                "AB100XY",
                "AB10OXY",
                "AB1O0XY",
                "AB1OOXY",
            ],
        )
        # Standard 7-char plate without space still generates spaced + spaceless forms
        self.assertEqual(
            generate_plate_variations("ab10cde"),
            ["AB10 CDE", "AB1O CDE", "AB10CDE", "AB1OCDE"],
        )
        self.assertEqual(generate_plate_variations("UNKNOWN"), [])
        self.assertEqual(generate_plate_variations(""), [])

        dt = datetime(2023, 5, 10, 8, 30, tzinfo=timezone.utc)
        desc = format_youtube_description(
            "Driver on phone.",
            footer="Cycling footage.",
            incident_dt=dt,
            vehicle_registration="AB10 OXY",
        )
        self.assertTrue(
            desc.endswith(
                "Cycling footage.\n\nRegistration: AB10 0XY, AB10 OXY, AB1O 0XY, AB1O OXY, AB100XY, AB10OXY, AB1O0XY, AB1OOXY"
            )
        )

    def test_force_reupload_deletes_superseded_video_id(self):
        self._add_rendered_video("REF-1", "01/09/2026 09:00", "Updated Video")
        seed_upload(
            state_file=self.state_file,
            report_ref="REF-1",
            published_at="2026-12-05T18:00:00Z",
            video_id="old_vid_123",
        )

        fake_insert_req = MagicMock()
        fake_insert_req.next_chunk.return_value = (None, {"id": "new_vid_456"})
        fake_thumb_req = MagicMock()
        fake_thumb_req.execute.return_value = {}
        fake_delete_req = MagicMock()
        fake_delete_req.execute.return_value = None

        fake_service = MagicMock()
        fake_service.videos.return_value.insert.return_value = fake_insert_req
        fake_service.videos.return_value.delete.return_value = fake_delete_req
        fake_service.thumbnails.return_value.set.return_value = fake_thumb_req

        cfg = AppConfig(
            output_dir=self.output_dir,
            youtube=YouTubeSettings(state_file=self.state_file),
        )
        with patch.dict(sys.modules, _make_fake_googleapiclient()):
            summary = upload_queued_videos(
                cfg=cfg,
                service=fake_service,
                only_ref="REF-1",
                force=True,
                publish_now=True,
            )

        self.assertEqual(summary["uploaded"], 1)
        fake_service.videos.return_value.delete.assert_called_once_with(id="old_vid_123")
        state = load_upload_state(self.state_file)
        self.assertEqual(state["REF-1"]["video_id"], "new_vid_456")

    def test_thumbnail_seek_uses_dynamic_teaser_bounds(self):
        self._add_rendered_video("REF-DYN", "15/06/2025 08:30", title="Van Rear-Ends Cyclist")
        meta_path = self.output_dir / "REF-DYN_metadata.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.update({
            "incident_timestamp": 118.0,
            "thumbnail_timestamp": 128.0,
            "teaser_start": 114.0,
            "teaser_end": 130.0,
        })
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        fake_insert_req = MagicMock()
        fake_insert_req.next_chunk.return_value = (None, {"id": "VID_DYN"})
        fake_service = MagicMock()
        fake_service.videos.return_value.insert.return_value = fake_insert_req

        captured_seek = {}

        def fake_ensure_thumb(output_dir, report_ref, completed_video, seek_seconds):
            captured_seek["seek"] = seek_seconds
            thumb = output_dir / f"{report_ref}_thumbnail.jpg"
            thumb.write_bytes(b"jpg")
            return thumb

        cfg = AppConfig(
            output_dir=self.output_dir,
            youtube=YouTubeSettings(state_file=self.state_file, upload_thumbnail=True),
        )
        with (
            patch.dict(sys.modules, _make_fake_googleapiclient()),
            patch("cycling_video_creator.youtube_uploader.ensure_thumbnail", side_effect=fake_ensure_thumb),
        ):
            summary = upload_queued_videos(cfg=cfg, service=fake_service, draft_only=True)

        self.assertEqual(summary["uploaded"], 1)
        # 128.0 - 114.0 = 14.0s inside dynamic teaser
        self.assertAlmostEqual(captured_seek["seek"], 14.0, places=2)

    def test_compute_short_publish_at_preserves_local_time_across_dst(self):
        # 2026-03-28 is GMT (18:00Z); 2026-03-29 is BST (18:00 local = 17:00Z)
        self.assertEqual(
            compute_short_publish_at("2026-03-28T18:00:00Z", "Europe/London", offset_days=1),
            "2026-03-29T17:00:00Z",
        )
        self.assertEqual(
            compute_short_publish_at("2026-12-04T18:00:00Z", "Europe/London", offset_days=1),
            "2026-12-05T18:00:00Z",
        )

    def test_format_short_description_includes_full_video_link_and_hashtags(self):
        desc = format_short_description(
            raw_desc="Close pass on High Street.",
            incident_dt=datetime(2026, 6, 10, 9, 0, tzinfo=timezone.utc),
            vehicle_registration="AB12 CDE",
            regular_video_id="reg123",
            hashtags=["#shorts", "cycling"],
        )
        self.assertIn("Full video: https://youtu.be/reg123", desc)
        self.assertIn("Recorded in June 2026.", desc)
        self.assertIn("#shorts #cycling", desc)

    def test_descriptions_never_duplicate_existing_month_year_even_if_year_differs(self):
        mismatched_dt = datetime(2025, 10, 25, 8, 20, tzinfo=timezone.utc)
        raw = "Driver caught on phone in traffic. Recorded in October 2021."

        reg_desc = format_youtube_description(
            raw_desc=raw,
            incident_dt=mismatched_dt,
            vehicle_registration="AB12 CDE",
        )
        self.assertIn("Recorded in October 2021.", reg_desc)
        self.assertNotIn("Recorded in October 2025.", reg_desc)

        short_desc = format_short_description(
            raw_desc=raw,
            incident_dt=mismatched_dt,
            vehicle_registration="AB12 CDE",
            regular_video_id="reg123",
            hashtags=["#shorts", "#cycling"],
        )
        self.assertIn("Recorded in October 2021.", short_desc)
        self.assertNotIn("Recorded in October 2025.", short_desc)

    def test_dual_upload_staggered_schedule_and_force_deletes_old_short(self):
        self._add_rendered_video("REF-S", "01/09/2026 09:00", "Wrong Way Van")
        (self.output_dir / "REF-S_short.mp4").write_bytes(b"fake-short-mp4")

        seed_upload(
            state_file=self.state_file,
            report_ref="REF-PREV",
            published_at="2026-12-02T18:00:00Z",
        )
        cfg = AppConfig(
            output_dir=self.output_dir,
            youtube=YouTubeSettings(state_file=self.state_file, upload_thumbnail=False),
            shorts=ShortsSettings(enabled=True, publish_offset_days=1),
        )
        now = datetime(2026, 12, 2, 19, 0, tzinfo=timezone.utc)

        dry = upload_queued_videos(cfg=cfg, dry_run=True, now=now)
        self.assertEqual(dry["items"][0]["publish_at"], "2026-12-04T18:00:00Z")
        self.assertEqual(dry["items"][0]["short_publish_at"], "2026-12-05T18:00:00Z")

        fake_req1 = MagicMock()
        fake_req1.next_chunk.return_value = (None, {"id": "reg_id_1"})
        fake_req2 = MagicMock()
        fake_req2.next_chunk.return_value = (None, {"id": "short_id_1"})
        fake_service = MagicMock()
        fake_service.videos.return_value.insert.side_effect = [fake_req1, fake_req2]

        with patch.dict(sys.modules, _make_fake_googleapiclient()):
            summary = upload_queued_videos(cfg=cfg, service=fake_service, now=now)

        self.assertEqual(summary["uploaded"], 1)
        self.assertEqual(summary["shorts_uploaded"], 1)
        self.assertEqual(fake_service.videos.return_value.insert.call_count, 2)
        short_body = fake_service.videos.return_value.insert.call_args_list[1].kwargs["body"]
        self.assertEqual(short_body["status"]["publishAt"], "2026-12-05T18:00:00Z")
        self.assertIn("Full video: https://youtu.be/reg_id_1", short_body["snippet"]["description"])
        self.assertIn("shorts", short_body["snippet"]["tags"])

        state = load_upload_state(self.state_file)
        self.assertTrue(is_short_uploaded(state, "REF-S"))
        self.assertEqual(state["REF-S"]["short"]["youtube_url"], "https://youtube.com/shorts/short_id_1")
        meta = json.loads((self.output_dir / "REF-S_metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["youtube_short"]["video_id"], "short_id_1")

        # Force re-upload with shorts_only deletes superseded Short ID
        fake_req3 = MagicMock()
        fake_req3.next_chunk.return_value = (None, {"id": "short_id_2"})
        fake_service.videos.return_value.insert.side_effect = [fake_req3]
        with patch.dict(sys.modules, _make_fake_googleapiclient()):
            res_force = upload_queued_videos(
                cfg=cfg,
                service=fake_service,
                only_ref="REF-S",
                shorts_only=True,
                force=True,
                publish_now=True,
            )
        self.assertEqual(res_force["shorts_uploaded"], 1)
        fake_service.videos.return_value.delete.assert_called_once_with(id="short_id_1")

    def test_no_shorts_flag_skips_short_upload(self):
        self._add_rendered_video("REF-NS", "01/09/2026 09:00", "Regular Only")
        (self.output_dir / "REF-NS_short.mp4").write_bytes(b"fake-short-mp4")

        fake_req = MagicMock()
        fake_req.next_chunk.return_value = (None, {"id": "reg_only"})
        fake_service = MagicMock()
        fake_service.videos.return_value.insert.return_value = fake_req

        cfg = AppConfig(
            output_dir=self.output_dir,
            youtube=YouTubeSettings(state_file=self.state_file, upload_thumbnail=False),
            shorts=ShortsSettings(enabled=True),
        )
        with patch.dict(sys.modules, _make_fake_googleapiclient()):
            summary = upload_queued_videos(
                cfg=cfg,
                service=fake_service,
                upload_shorts=False,
                draft_only=True,
            )
        self.assertEqual(summary["uploaded"], 1)
        self.assertEqual(summary["shorts_uploaded"], 0)
        self.assertEqual(fake_service.videos.return_value.insert.call_count, 1)

    def test_update_uploaded_metadata_updates_changed_skips_unchanged_and_respects_flags(self):
        ref = "966-00001-25-0101-VE"
        self._add_rendered_video(ref, "15/06/2025 08:30", title="Updated Title AB12 CDE")
        meta_path = self.output_dir / f"{ref}_metadata.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["vehicle_registration"] = "AB12 CDE"
        meta["suggested_youtube_description"] = "Updated description body."
        meta_path.write_text(json.dumps(meta), encoding="utf-8")

        state = {}
        state[ref] = {
            "video_id": "TEST_VID_001",
            "title": "Old Title",
            "publish_at": "2026-12-01T18:00:00Z",
            "status": "uploaded",
        }
        record_short_upload(
            state=state,
            report_ref=ref,
            video_id="TEST_SHORT_001",
            title="Old Title",
            publish_at="2026-12-02T18:00:00Z",
            thumbnail_uploaded=False,
        )
        save_upload_state(self.state_file, state)

        cfg = AppConfig(
            output_dir=self.output_dir,
            youtube=YouTubeSettings(
                state_file=self.state_file,
                default_tags=["cycling", "dashcam"],
                description_footer="Footer text.",
            ),
            shorts=ShortsSettings(enabled=True, hashtags=["#shorts", "#cycling"]),
        )

        # Dry run calls nothing on service
        dry_service = MagicMock()
        dry = update_uploaded_metadata(cfg=cfg, service=dry_service, only_ref=ref, dry_run=True)
        self.assertEqual([i["status"] for i in dry["items"]], ["dry_run", "dry_run"])
        dry_service.videos.assert_not_called()

        # Live update modifies both regular and Short, preserving categoryId
        fake_service = MagicMock()
        reg_snippet = {
            "title": "Old Title",
            "description": "Old description",
            "tags": ["cycling"],
            "categoryId": "2",
            "defaultLanguage": "en-GB",
        }
        short_snippet = {
            "title": "Old Title",
            "description": "Old short description",
            "tags": ["cycling"],
            "categoryId": "2",
        }
        fake_service.videos.return_value.list.return_value.execute.side_effect = [
            {"items": [{"id": "TEST_VID_001", "snippet": reg_snippet}]},
            {"items": [{"id": "TEST_SHORT_001", "snippet": short_snippet}]},
        ]
        summary = update_uploaded_metadata(cfg=cfg, service=fake_service, only_ref=ref)
        self.assertEqual(summary["updated"], 2)
        self.assertEqual(summary["unchanged"], 0)
        self.assertEqual(fake_service.videos.return_value.update.call_count, 2)

        reg_update_body = fake_service.videos.return_value.update.call_args_list[0].kwargs["body"]
        self.assertEqual(reg_update_body["id"], "TEST_VID_001")
        self.assertEqual(reg_update_body["snippet"]["title"], "Updated Title AB12 CDE")
        self.assertEqual(reg_update_body["snippet"]["categoryId"], "2")
        self.assertEqual(reg_update_body["snippet"]["defaultLanguage"], "en-GB")
        self.assertEqual(reg_update_body["snippet"]["tags"], ["cycling", "dashcam"])
        self.assertIn("Recorded in June 2025.", reg_update_body["snippet"]["description"])

        short_update_body = fake_service.videos.return_value.update.call_args_list[1].kwargs["body"]
        self.assertEqual(short_update_body["id"], "TEST_SHORT_001")
        self.assertEqual(short_update_body["snippet"]["tags"], ["cycling", "dashcam", "shorts"])
        self.assertIn("Full video: https://youtu.be/TEST_VID_001", short_update_body["snippet"]["description"])

        updated_state = load_upload_state(self.state_file)
        self.assertEqual(updated_state[ref]["title"], "Updated Title AB12 CDE")
        self.assertEqual(updated_state[ref]["short"]["title"], "Updated Title AB12 CDE")

        # Re-running with matching snippets skips videos.update
        fake_service.videos.return_value.update.reset_mock()
        fake_service.videos.return_value.list.return_value.execute.side_effect = [
            {"items": [{"id": "TEST_VID_001", "snippet": reg_update_body["snippet"]}]},
            {"items": [{"id": "TEST_SHORT_001", "snippet": short_update_body["snippet"]}]},
        ]
        summary_noop = update_uploaded_metadata(cfg=cfg, service=fake_service, only_ref=ref)
        self.assertEqual(summary_noop["updated"], 0)
        self.assertEqual(summary_noop["unchanged"], 2)
        fake_service.videos.return_value.update.assert_not_called()

        # Respect include_regular=False / include_shorts=False
        fake_service.videos.return_value.list.return_value.execute.side_effect = [
            {"items": [{"id": "TEST_SHORT_001", "snippet": short_update_body["snippet"]}]},
        ]
        short_only = update_uploaded_metadata(
            cfg=cfg, service=fake_service, only_ref=ref, include_regular=False, include_shorts=True
        )
        self.assertEqual(len(short_only["items"]), 1)
        self.assertTrue(short_only["items"][0]["is_short"])

        fake_service.videos.return_value.list.return_value.execute.side_effect = [
            {"items": [{"id": "TEST_VID_001", "snippet": reg_update_body["snippet"]}]},
        ]
        reg_only = update_uploaded_metadata(
            cfg=cfg, service=fake_service, only_ref=ref, include_regular=True, include_shorts=False
        )
        self.assertEqual(len(reg_only["items"]), 1)
        self.assertFalse(reg_only["items"][0]["is_short"])


if __name__ == "__main__":
    unittest.main()
