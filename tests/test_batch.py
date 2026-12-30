import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cycling_video_creator.batch import (
    discover_report_pdfs,
    extract_report_ref_from_filename,
    run_batch,
    run_render_approved_batch,
    run_unreported_batch,
)


class TestBatchRunner(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.work_dir = Path(self.temp_dir.name)

        self.reports_dir = self.work_dir / "reports"
        self.videos_dir = self.work_dir / "videos"
        self.output_dir = self.work_dir / "output"

        self.reports_dir.mkdir()
        self.videos_dir.mkdir()
        self.output_dir.mkdir()

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_extract_report_ref_from_filename(self):
        self.assertEqual(
            extract_report_ref_from_filename(Path("FormSubmission-966VE-form966-00001-25-0101-ve.pdf")),
            "966-00001-25-0101-VE",
        )
        self.assertEqual(
            extract_report_ref_from_filename(Path("formsubmission-966ve-form-966-00002-24-0101-ve.pdf")),
            "966-00002-24-0101-VE",
        )
        self.assertEqual(
            extract_report_ref_from_filename(Path("formsubmission-207ab-form-207-00003-24-0101-abcd.pdf")),
            "207-00003-24-0101-ABCD",
        )
        self.assertEqual(
            extract_report_ref_from_filename(Path("formsubmission-207ef-form-207-00004-22-0101-efgh.pdf")),
            "207-00004-22-0101-EFGH",
        )
        self.assertEqual(
            extract_report_ref_from_filename(Path("other_report.pdf")),
            "other_report",
        )

    def test_discover_report_pdfs_filter_form_submissions(self):
        (self.reports_dir / "FormSubmission-966VE-form966-1001-26-0101-ve.pdf").touch()
        (self.reports_dir / "formsubmission-966ve-form-966-00002-24-0101-ve.pdf").touch()
        (self.reports_dir / "police_warning_letter.pdf").touch()
        (self.reports_dir / "notes.txt").touch()

        all_pdfs = discover_report_pdfs(self.reports_dir, only_form_submissions=False)
        self.assertEqual(len(all_pdfs), 3)

        only_forms = discover_report_pdfs(self.reports_dir, only_form_submissions=True)
        self.assertEqual(len(only_forms), 2)
        self.assertNotIn("police_warning_letter.pdf", [p.name for p in only_forms])

    def test_run_batch_skips_existing_isolates_failures_and_writes_summary(self):
        # 1. Report with matching video -> should succeed
        pdf_ok = self.reports_dir / "FormSubmission-966VE-form966-1001-26-0101-ve.pdf"
        pdf_ok.write_bytes(b"Incident description\nClose pass\nEvidence\nCLIP_OK.mp4")

        # Duplicate addendum PDF for the same ref -> should be deduplicated
        pdf_dup = self.reports_dir / "FormSubmission-966VE-form966-1001-26-0101-ve + addendum.pdf"
        pdf_dup.write_bytes(b"Incident description\nAddendum")

        # 2. Report with already-existing completed MP4 -> should be skipped
        pdf_skip = self.reports_dir / "FormSubmission-966VE-form966-2002-26-0101-ve.pdf"
        pdf_skip.write_bytes(b"Incident description\nCLIP_SKIP.mp4")
        existing_out = self.output_dir / "966-2002-26-0101-VE_completed.mp4"
        existing_out.write_bytes(b"existing-video-content")

        # 3. Report with missing video -> should fail cleanly without aborting batch
        pdf_fail = self.reports_dir / "FormSubmission-966VE-form966-3003-26-0101-ve.pdf"
        pdf_fail.write_bytes(b"Incident description\nMISSING_VIDEO.mp4")

        # Create real tiny video for CLIP_OK.mp4
        clip_ok = self.videos_dir / "CLIP_OK.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-t", "2",
                "-f", "lavfi",
                "-i", "testsrc=size=320x240:rate=10",
                "-t", "2",
                "-f", "lavfi",
                "-i", "anullsrc=r=44100:cl=stereo",
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                str(clip_ok),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            summary = run_batch(
                reports_dir=self.reports_dir,
                videos_dir=self.videos_dir,
                output_dir=self.output_dir,
                only_form_submissions=True,
                overwrite=False,
                delay_seconds=0.0,
                offline_fallback=True,
                teaser_before=0.5,
                teaser_after=0.5,
                screen_duration=0.5,
            )

        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["succeeded"], 1)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["failed"], 1)

        out_ok = self.output_dir / "966-1001-26-0101-VE_completed.mp4"
        self.assertTrue(out_ok.exists())
        self.assertGreater(out_ok.stat().st_size, 0)
        self.assertEqual(existing_out.read_bytes(), b"existing-video-content")

        summary_file = self.output_dir / "batch_summary.json"
        self.assertTrue(summary_file.exists())
        saved = json.loads(summary_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["succeeded"], 1)
        self.assertEqual(saved["skipped"], 1)
        self.assertEqual(saved["failed"], 1)

    def test_run_batch_skips_already_uploaded_in_state_file(self):
        from cycling_video_creator.upload_state import seed_upload

        pdf_uploaded = self.reports_dir / "FormSubmission-966VE-form966-00005-22-0101-ve.pdf"
        pdf_uploaded.write_bytes(b"Incident description\nMISSING_VIDEO.mp4")

        state_file = self.work_dir / "youtube_upload_state.json"
        seed_upload(
            state_file=state_file,
            report_ref="966-00005-22-0101-VE",
            published_at="2025-01-15T18:00:00Z",
            video_id="TEST_VID_001",
        )

        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "YOUTUBE_STATE_FILE": str(state_file)}):
            summary = run_batch(
                reports_dir=self.reports_dir,
                videos_dir=self.videos_dir,
                output_dir=self.output_dir,
                only_form_submissions=True,
                delay_seconds=0.0,
                offline_fallback=True,
            )

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["failed"], 0)
        self.assertEqual(summary["items"][0]["reason"], "already_uploaded")

    def test_run_batch_with_upload_dry_run(self):
        pdf = self.reports_dir / "FormSubmission-966VE-form966-1001-26-0101-ve.pdf"
        pdf.write_bytes(b"Incident description\nCLIP_OK.mp4")

        clip_ok = self.videos_dir / "CLIP_OK.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-t", "2",
                "-f", "lavfi",
                "-i", "testsrc=size=320x240:rate=10",
                "-t", "2",
                "-f", "lavfi",
                "-i", "anullsrc=r=44100:cl=stereo",
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-c:a", "aac",
                str(clip_ok),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Render once first, then run_batch(..., dry_run=True, upload=True)
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            run_batch(
                reports_dir=self.reports_dir,
                videos_dir=self.videos_dir,
                output_dir=self.output_dir,
                only_form_submissions=True,
                delay_seconds=0.0,
                offline_fallback=True,
                teaser_before=0.5,
                teaser_after=0.5,
                screen_duration=0.5,
            )
            summary = run_batch(
                reports_dir=self.reports_dir,
                videos_dir=self.videos_dir,
                output_dir=self.output_dir,
                only_form_submissions=True,
                delay_seconds=0.0,
                dry_run=True,
                upload=True,
            )

        self.assertIn("upload", summary)
        self.assertTrue(summary["upload"]["dry_run"])
        self.assertEqual(summary["upload"]["selected"], 1)
        self.assertEqual(summary["upload"]["items"][0]["report_ref"], "966-1001-26-0101-VE")

    def test_run_batch_sorts_oldest_first_and_limit_skips_uploaded(self):
        from cycling_video_creator.upload_state import seed_upload

        # Create 2024, 2021 (uploaded), 2021 (missing clip -> fails), 2021 (pending), and 2022 (pending) PDFs
        (self.videos_dir / "CLIP_OK.mp4").write_bytes(b"fake-mp4")
        (self.reports_dir / "formsubmission-207ab-form-207-00003-24-0101-abcd.pdf").write_bytes(b"CLIP_OK.mp4")
        (self.reports_dir / "formsubmission-966ve-form-966-1001-21-0101-ve.pdf").write_bytes(b"CLIP_OK.mp4")
        (self.reports_dir / "formsubmission-966ve-form-966-1500-21-0101-ve.pdf").write_bytes(b"MISSING_CLIP.mp4")
        (self.reports_dir / "formsubmission-966ve-form-966-2002-21-0101-ve.pdf").write_bytes(b"CLIP_OK.mp4")
        (self.reports_dir / "formsubmission-207ef-form-207-500-22-0101-efgh.pdf").write_bytes(b"CLIP_OK.mp4")

        state_file = self.work_dir / "youtube_upload_state.json"
        seed_upload(
            state_file=state_file,
            report_ref="966-1001-21-0101-VE",
            published_at="2026-12-01T18:00:00Z",
        )

        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "YOUTUBE_STATE_FILE": str(state_file)}):
            summary = run_batch(
                reports_dir=self.reports_dir,
                videos_dir=self.videos_dir,
                output_dir=self.output_dir,
                only_form_submissions=True,
                limit=2,
                delay_seconds=0.0,
                dry_run=True,
                offline_fallback=True,
            )

        # Should skip 966-1001 (uploaded), ignore 966-1500 failure against limit, and still
        # succeed on the next 2 oldest: 966-2002 (2021) and 207-500 (2022), NOT 2024!
        self.assertEqual(summary["skipped"], 1)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["succeeded"], 2)
        processed_refs = [i["report_ref"] for i in summary["items"] if i["status"] == "ok"]
        self.assertEqual(processed_refs, ["966-2002-21-0101-VE", "207-500-22-0101-EFGH"])

    def test_run_unreported_batch_and_render_approved(self):
        # Reported clip should be excluded
        (self.reports_dir / "FormSubmission-966VE-form966-1001-26-0101-ve.pdf").write_bytes(
            b"Evidence\nCLIP_REPORTED.mp4"
        )
        for name in ("CLIP_REPORTED.mp4", "CLIP_UNREPORTED.mp4"):
            subprocess.run(
                [
                    "ffmpeg", "-y", "-t", "2",
                    "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                    "-t", "2", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(self.videos_dir / name),
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

        review_state_file = self.work_dir / "Backups" / "video_review_state.json"
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            summary = run_unreported_batch(
                videos_dir=self.videos_dir,
                reports_dir=self.reports_dir,
                output_dir=self.output_dir,
                delay_seconds=0.0,
                offline_fallback=True,
                review_state_file=str(review_state_file),
            )

        self.assertEqual(summary["total"], 1)
        self.assertEqual(summary["needs_review"], 1)
        self.assertTrue(review_state_file.is_file())

        # Simulate approving in web UI then running --render-approved
        meta_path = self.output_dir / "CLIP_UNREPORTED_metadata.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["review_status"] = "approved"
        meta_path.write_text(json.dumps(meta), encoding="utf-8")

        render_summary = run_render_approved_batch(
            output_dir=self.output_dir,
            videos_dir=self.videos_dir,
            review_state_file=str(review_state_file),
        )
        self.assertEqual(render_summary["rendered"], 1)
        self.assertTrue((self.output_dir / "CLIP_UNREPORTED_completed.mp4").is_file())


if __name__ == "__main__":
    unittest.main()
