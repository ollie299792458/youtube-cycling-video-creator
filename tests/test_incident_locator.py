import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from cycling_video_creator.incident_locator import (
    compute_search_window,
    compute_teaser_bounds,
    create_analysis_proxy,
    detect_incident_timestamp,
    locate_incident,
)
from cycling_video_creator.models import ExplanationScreen, IncidentReportData


class TestIncidentLocator(unittest.TestCase):
    def test_compute_search_window_short_and_long_clips(self):
        # Short clip (<= 180s): searches whole clip
        self.assertEqual(compute_search_window(135.0, 60.0), (0.0, 135.0))
        # Long clip (265s) centered at 120s -> [30s, 180s]
        self.assertEqual(compute_search_window(265.0, 120.0), (30.0, 180.0))
        # Long clip near end -> clamped to last 180s
        self.assertEqual(compute_search_window(265.0, 240.0), (85.0, 180.0))
        # Long clip near start -> clamped to 0.0
        self.assertEqual(compute_search_window(265.0, 20.0), (0.0, 180.0))

    def test_create_proxy_and_detect_with_mock_gemini(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            src_video = work / "source.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-t", "4",
                    "-f", "lavfi",
                    "-i", "testsrc=size=640x360:rate=15",
                    "-c:v", "libx264",
                    "-pix_fmt", "yuv420p",
                    str(src_video),
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            proxy = work / "proxy.mp4"
            create_analysis_proxy(src_video, proxy, start_seconds=0.0, duration_seconds=4.0)
            self.assertTrue(proxy.is_file())
            self.assertGreater(proxy.stat().st_size, 0)

            report = IncidentReportData(
                report_reference="966-TEST",
                vehicle_registration="AB12 CDE",
                vehicle_details="Red Bus",
                explanation_screens=[ExplanationScreen(heading="", body_text="Bus left-hooked cyclist.")],
            )

            # Missing API key returns None gracefully
            with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
                self.assertIsNone(
                    detect_incident_timestamp(src_video, 4.0, report, rough_timestamp=2.0, api_key="")
                )

            # Mocked Gemini response returns refined teaser & thumbnail timestamps
            fake_interaction = MagicMock()
            fake_interaction.output_text = json.dumps({
                "found": True,
                "incident_start_seconds": 1.0,
                "incident_peak_seconds": 3.0,
                "incident_end_seconds": 3.0,
                "reason": "Red bus cuts across cyclist",
            })
            fake_client = MagicMock()
            fake_client.interactions.create.return_value = fake_interaction

            with patch("google.genai.Client", return_value=fake_client):
                located = locate_incident(
                    src_video,
                    duration=4.0,
                    report_data=report,
                    rough_timestamp=2.0,
                    model="gemini-3.8-flash",
                    api_key="fake-key",
                )
            self.assertIsNotNone(located)
            # Peak is 3.0s (used for slow-mo & thumbnail); 4s clip -> teaser [0.0, 4.0]
            self.assertEqual(located.incident_timestamp, 3.0)
            self.assertEqual(located.thumbnail_timestamp, 3.0)
            self.assertEqual(located.teaser_start, 0.0)
            self.assertEqual(located.teaser_end, 4.0)

            # Longer incident (58s..67s, peak 65s) expands teaser beyond 10s to cover full manoeuvre
            fake_interaction_late_peak = MagicMock()
            fake_interaction_late_peak.output_text = json.dumps({
                "found": True,
                "incident_start_seconds": 58.0,
                "incident_peak_seconds": 65.0,
                "incident_end_seconds": 67.0,
                "reason": "Blue Hatchback pulls sudden U-turn",
            })
            fake_client.interactions.create.return_value = fake_interaction_late_peak
            with patch("google.genai.Client", return_value=fake_client):
                located_late = locate_incident(
                    src_video,
                    duration=120.0,
                    report_data=report,
                    rough_timestamp=60.0,
                    model="gemini-3.8-flash",
                    api_key="fake-key",
                )
            self.assertIsNotNone(located_late)
            self.assertEqual(located_late.incident_timestamp, 65.0)
            self.assertEqual(located_late.thumbnail_timestamp, 65.0)
            # 58.0 - 1.5 = 56.5s to 67.0 + 1.5 = 68.5s (12.0s teaser)
            self.assertEqual(located_late.teaser_start, 56.5)
            self.assertEqual(located_late.teaser_end, 68.5)

            # Rear-end collision: impact at 118.0s, vehicle reappears clearly at 128.0s
            fake_interaction_rear_end = MagicMock()
            fake_interaction_rear_end.output_text = json.dumps({
                "found": True,
                "incident_start_seconds": 115.0,
                "incident_peak_seconds": 118.0,
                "incident_end_seconds": 129.0,
                "thumbnail_seconds": 128.0,
                "reason": "Van rear-ends cyclist from behind then reappears in view",
            })
            fake_client.interactions.create.return_value = fake_interaction_rear_end
            with patch("google.genai.Client", return_value=fake_client):
                located_rear = locate_incident(
                    src_video,
                    duration=180.0,
                    report_data=report,
                    rough_timestamp=70.0,
                    model="gemini-3.8-flash",
                    api_key="fake-key",
                )
            self.assertIsNotNone(located_rear)
            self.assertEqual(located_rear.incident_timestamp, 118.0)
            self.assertEqual(located_rear.thumbnail_timestamp, 128.0)
            self.assertEqual(located_rear.teaser_start, 113.5)
            self.assertEqual(located_rear.teaser_end, 130.5)

    def test_compute_teaser_bounds_min_and_max_clamping(self):
        # Short 2s close pass -> expands to 10s minimum around incident
        self.assertEqual(compute_teaser_bounds(42.0, 43.0, 44.0, duration=120.0), (38.0, 48.0))
        # Medium 12s manoeuvre -> expands to 15s (with 1.5s padding each side)
        self.assertEqual(compute_teaser_bounds(56.0, 65.0, 68.0, duration=120.0), (54.5, 69.5))
        # Very long 40s approach -> capped at 25s max while keeping peak + aftermath inside
        t_start, t_end = compute_teaser_bounds(20.0, 58.0, 60.0, duration=120.0)
        self.assertAlmostEqual(t_end - t_start, 25.0, places=1)
        self.assertLess(t_start, 58.0)
        self.assertGreaterEqual(t_end, 61.0)

    def test_verification_rejection_triggers_retry_and_prompt_includes_description(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            src_video = work / "source.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-t", "10",
                    "-f", "lavfi",
                    "-i", "testsrc=size=640x360:rate=15",
                    "-c:v", "libx264",
                    "-pix_fmt", "yuv420p",
                    str(src_video),
                ],
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            report = IncidentReportData(
                report_reference="966-VERIFY",
                vehicle_registration="XY34 ZZZ",
                vehicle_details="White Luton Box Van",
                explanation_screens=[ExplanationScreen(heading="", body_text="Moped jumped red light.")],
                suggested_youtube_description="Rides straight through a red light after the cyclist has already stopped.",
            )

            pass1_wrong = MagicMock()
            pass1_wrong.output_text = json.dumps({
                "found": True,
                "incident_start_seconds": 6.0,
                "incident_peak_seconds": 7.0,
                "incident_end_seconds": 8.0,
                "thumbnail_seconds": 7.0,
                "reason": "Oncoming moped crossing junction",
            })
            verify_reject = MagicMock()
            verify_reject.output_text = json.dumps({
                "verified": False,
                "mismatch_reason": "That vehicle is travelling the opposite direction on a green light.",
            })
            pass1_fixed = MagicMock()
            pass1_fixed.output_text = json.dumps({
                "found": True,
                "incident_start_seconds": 1.0,
                "incident_peak_seconds": 2.5,
                "incident_end_seconds": 4.0,
                "thumbnail_seconds": 3.0,
                "reason": "Same-direction vehicle crosses red stop line",
            })
            verify_ok = MagicMock()
            verify_ok.output_text = json.dumps({
                "verified": True,
                "mismatch_reason": "",
            })

            fake_client = MagicMock()
            fake_client.interactions.create.side_effect = [
                pass1_wrong,
                verify_reject,
                pass1_fixed,
                verify_ok,
            ]
            with patch("google.genai.Client", return_value=fake_client):
                located = locate_incident(
                    src_video,
                    duration=10.0,
                    report_data=report,
                    model="gemini-3.8-flash",
                    api_key="fake-key",
                )

            self.assertIsNotNone(located)
            self.assertEqual(located.incident_timestamp, 2.5)
            self.assertEqual(located.thumbnail_timestamp, 3.0)
            self.assertTrue(located.verified)
            self.assertEqual(fake_client.interactions.create.call_count, 4)

            first_prompt = fake_client.interactions.create.call_args_list[0].kwargs["input"][0]["text"]
            self.assertIn("after the cyclist has already stopped", first_prompt)
            self.assertIn("RED-LIGHT JUMPS", first_prompt)
            self.assertIn("Luton box van", first_prompt)

            retry_prompt = fake_client.interactions.create.call_args_list[2].kwargs["input"][0]["text"]
            self.assertIn("PREVIOUS CANDIDATE REJECTED", retry_prompt)
            self.assertIn("opposite direction", retry_prompt)


if __name__ == "__main__":
    unittest.main()
