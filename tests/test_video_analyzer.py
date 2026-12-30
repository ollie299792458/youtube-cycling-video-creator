import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from cycling_video_creator.config import AppConfig
from cycling_video_creator.video_analyzer import (
    analyze_unreported_video,
    create_inference_proxy,
    determine_review_status,
    extract_video_incident_date,
    generate_copy_from_notes,
)
from cycling_video_creator.video_editor import probe_video


def _make_test_clip(path: Path, with_audio: bool = True) -> None:
    cmd = [
        "ffmpeg", "-y",
        "-t", "3",
        "-f", "lavfi",
        "-i", "testsrc=size=640x360:rate=15",
    ]
    if with_audio:
        cmd.extend(["-t", "3", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"])
    cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p"])
    if with_audio:
        cmd.extend(["-c:a", "aac"])
    cmd.append(str(path))
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class TestVideoAnalyzer(unittest.TestCase):
    def test_determine_review_status_routing(self):
        status_ok, reasons_ok = determine_review_status(
            found=True,
            incident_category="close_pass",
            confidence_score=0.92,
            confidence_level="high",
            vehicle_registration="AB12 CDE",
            candidate_count=1,
            uncertainty_reasons=[],
        )
        self.assertEqual(status_ok, "auto_approved")
        self.assertEqual(reasons_ok, [])

        status_no_plate, reasons_no_plate = determine_review_status(
            found=True,
            incident_category="close_pass",
            confidence_score=0.95,
            confidence_level="high",
            vehicle_registration=None,
            candidate_count=1,
            uncertainty_reasons=[],
            require_review_if_no_plate=True,
        )
        self.assertEqual(status_no_plate, "needs_review")
        self.assertTrue(any("plate" in r for r in reasons_no_plate))

        status_low, _ = determine_review_status(
            found=True,
            incident_category="close_pass",
            confidence_score=0.45,
            confidence_level="low",
            vehicle_registration="AB12 CDE",
            candidate_count=1,
            uncertainty_reasons=["too dark"],
        )
        self.assertEqual(status_low, "needs_review")

    def test_extract_video_incident_date_from_filename(self):
        dt = extract_video_incident_date(Path("/tmp/20250615_0830_close_pass.mp4"))
        self.assertEqual(dt, "2025-06-15 08:30")

    def test_create_proxy_and_analyze_with_pass2_plate_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            clip = work / "20250615_0830_close_pass.mp4"
            _make_test_clip(clip, with_audio=True)
            props = probe_video(clip)

            proxy = work / "proxy.mp4"
            create_inference_proxy(clip, proxy, props, fps=2, include_audio=True)
            self.assertTrue(proxy.is_file())
            self.assertGreater(proxy.stat().st_size, 0)

            cfg = AppConfig(gemini_api_key="fake-key")
            pass1_resp = MagicMock()
            pass1_resp.output_text = json.dumps({
                "found": True,
                "incident_category": "close_pass",
                "inferred_summary": "Silver hatchback passed within 0.5m.",
                "incident_start_seconds": 0.5,
                "incident_peak_seconds": 1.5,
                "candidate_timestamps": [],
                "vehicle_registration": None,
                "vehicle_details": "Silver hatchback",
                "location": None,
                "confidence_score": 0.91,
                "confidence_level": "high",
                "uncertainty_reasons": ["plate unreadable at 480p"],
                "explanation_screens": [
                    {"heading": "", "body_text": "Passing this close forces cyclists into the gutter."}
                ],
                "suggested_youtube_title": "Close Pass by Silver Hatchback",
                "suggested_youtube_description": "Close pass recorded in November 2026.",
            })

            pass2_resp = MagicMock()
            pass2_resp.output_text = json.dumps({
                "plate_readable": True,
                "vehicle_registration": "AB12 CDE",
                "vehicle_details": "Silver Hatchback",
                "confidence": 0.95,
                "notes": "Clearly visible in peak frame.",
            })

            fake_client = MagicMock()
            fake_client.interactions.create.side_effect = [pass1_resp, pass2_resp]

            with patch("google.genai.Client", return_value=fake_client):
                report, inc_ts, thumb_ts = analyze_unreported_video(clip, "clip_1", props, cfg)

            self.assertEqual(report.review_status, "auto_approved")
            self.assertEqual(report.vehicle_registration, "AB12 CDE")
            self.assertTrue(report.inference.plate_verified_high_res)
            self.assertEqual(inc_ts, 1.0)
            self.assertEqual(thumb_ts, 1.5)

    def test_offline_fallback_and_generate_copy_from_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            clip = work / "DJI_0001.mp4"
            _make_test_clip(clip, with_audio=False)
            props = probe_video(clip)
            cfg = AppConfig(gemini_api_key="")

            with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
                report, _, _ = analyze_unreported_video(
                    clip, "DJI_0001", props, cfg, allow_fallback=True
                )
            self.assertEqual(report.review_status, "needs_review")
            self.assertEqual(report.source_type, "inferred_video")

            fake_resp = MagicMock()
            fake_resp.output_text = json.dumps({
                "vehicle_registration": "AB21 CDE",
                "vehicle_details": "Black SUV",
                "explanation_screens": [
                    {"heading": "", "body_text": "AB21 CDE cut straight across the bike lane."}
                ],
                "suggested_youtube_title": "Left Hook - AB21 CDE",
                "suggested_youtube_description": "Recorded in November 2026.",
            })
            fake_client = MagicMock()
            fake_client.interactions.create.return_value = fake_resp

            with patch("google.genai.Client", return_value=fake_client):
                copy = generate_copy_from_notes(
                    user_notes="Black SUV left hooked me",
                    source_video=clip,
                    incident_timestamp=1.5,
                    duration=props.duration,
                    api_key="fake-key",
                    inspect_frames=False,
                )
            self.assertEqual(copy["vehicle_registration"], "AB21 CDE")
            self.assertEqual(len(copy["explanation_screens"]), 1)


if __name__ == "__main__":
    unittest.main()
