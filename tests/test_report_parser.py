import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from cycling_video_creator.config import ChannelSettings, load_config
from cycling_video_creator.report_parser import (
    _extract_pdf_incident_date,
    build_copywriting_rules,
    parse_police_report,
    sanitize_report_text,
)


class TestReportParserAndConfig(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.work_dir = Path(self.temp_dir.name)
        self.pdf_path = self.work_dir / "Report_999.pdf"
        self.pdf_path.write_bytes(b"Their vehicle details\nRegistration number\nXY99 ZZZ\nIncident description\nClose pass.")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_sanitize_strips_all_personal_details(self):
        sample_report = """
CUSTOMER COPY 966-00001-25-0101-VE
Page 1/5
Your statement
Checked
Your details
Title
Mr
First name
Jane
Surname
Doe
Date of birth
01/02/1990
Email address
jane.doe@example.com
Phone number
07700900123
Postcode
10, EXAMPLE ROAD
LONDON
SW1A 1AA
Your role in the incident
Cyclist
Their vehicle details
Registration number
AB12 CDE
Make
ExampleMake
Their details
First name
Secret Driver
Email address
driver@example.com
Incident details
Date of the incident
15/06/2025
Incident description
Van passed within 1.5m near a pedestrian crossing.
Evidence
File 1
Upload your evidence:
EX/1 20250615_0830_close_pass_AB12 CDE.mp4
1 min before and after the incident
Witnesses
First name
Witness Bob
Sign
Signature box
Jane Alice Doe
"""
        sanitized = sanitize_report_text(sample_report)
        # Incident, vehicle, and video details MUST be preserved
        self.assertIn("AB12 CDE", sanitized)
        self.assertIn("ExampleMake", sanitized)
        self.assertIn("Van passed within 1.5m", sanitized)
        self.assertIn("20250615_0830_close_pass_AB12 CDE.mp4", sanitized)
        # Personal details MUST be stripped
        for pii in [
            "Jane",
            "Doe",
            "01/02/1990",
            "jane.doe@example.com",
            "07700900123",
            "EXAMPLE ROAD",
            "SW1A 1AA",
            "Secret Driver",
            "driver@example.com",
            "Witness Bob",
            "Jane Alice Doe",
        ]:
            self.assertNotIn(pii, sanitized)

    def test_missing_api_key_raises_by_default(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": ""}):
            with self.assertRaises(RuntimeError):
                parse_police_report(self.pdf_path, api_key=None, allow_fallback=False)

    def test_gemini_interactions_api_call_sends_sanitized_text_not_raw_pdf(self):
        mock_response_json = json.dumps({
            "report_reference": "999",
            "incident_date": "2024-06-01 08:30",
            "location": "A10 High Road",
            "vehicle_registration": "XY99 ZZZ",
            "vehicle_details": "Blue BMW",
            "video_filenames": ["GH010999.MP4"],
            "incident_timestamp_seconds": 75.0,
            "explanation_screens": [
                {
                    "heading": "",
                    "body_text": "Was overtaking right before a junction really worth it?",
                },
                {
                    "heading": "",
                    "body_text": "XY99 ZZZ squeezed past well under 1.5 metres.",
                },
            ],
            "suggested_youtube_title": "Close Pass on A10 - XY99 ZZZ",
            "suggested_youtube_description": "Close pass footage.",
        })

        mock_interaction = MagicMock()
        mock_interaction.output_text = mock_response_json

        mock_client = MagicMock()
        mock_client.interactions.create.return_value = mock_interaction

        mock_genai_mod = types.ModuleType("google.genai")
        mock_genai_mod.Client = MagicMock(return_value=mock_client)
        mock_google_mod = types.ModuleType("google")
        mock_google_mod.genai = mock_genai_mod

        with patch.dict(sys.modules, {"google": mock_google_mod, "google.genai": mock_genai_mod}):
            result = parse_police_report(
                pdf_path=self.pdf_path,
                model="gemini-3.8-flash",
                api_key="test-api-key",
            )

        mock_genai_mod.Client.assert_called_once_with(api_key="test-api-key")
        mock_client.interactions.create.assert_called_once()
        call_kwargs = mock_client.interactions.create.call_args.kwargs
        self.assertEqual(call_kwargs["model"], "gemini-3.8-flash")
        self.assertEqual(call_kwargs["response_format"]["mime_type"], "application/json")
        # Must send plain sanitized text string, NOT a raw PDF document
        self.assertIsInstance(call_kwargs["input"], str)
        self.assertIn("XY99 ZZZ", call_kwargs["input"])

        self.assertEqual(result.report_reference, "999")
        self.assertEqual(result.video_filenames, ["GH010999.MP4"])
        self.assertEqual(result.incident_timestamp_seconds, 75.0)
        self.assertEqual(len(result.explanation_screens), 2)

    def test_prompt_includes_critical_guidance_and_user_feedback(self):
        mock_response_json = json.dumps({
            "report_reference": "999",
            "video_filenames": ["GH010999.MP4"],
            "explanation_screens": [
                {
                    "heading": "",
                    "body_text": "XY99 ZZZ cut straight across, forcing the cyclist to brake hard.",
                },
            ],
            "suggested_youtube_title": "Dangerous Cut Up - XY99 ZZZ",
            "suggested_youtube_description": "Close cut-up footage.",
        })

        mock_interaction = MagicMock()
        mock_interaction.output_text = mock_response_json

        mock_client = MagicMock()
        mock_client.interactions.create.return_value = mock_interaction

        mock_genai_mod = types.ModuleType("google.genai")
        mock_genai_mod.Client = MagicMock(return_value=mock_client)
        mock_google_mod = types.ModuleType("google")
        mock_google_mod.genai = mock_genai_mod

        with patch.dict(sys.modules, {"google": mock_google_mod, "google.genai": mock_genai_mod}):
            parse_police_report(
                pdf_path=self.pdf_path,
                model="gemini-3.8-flash",
                api_key="test-api-key",
                user_feedback="Mention the cyclist had to brake hard to avoid a collision.",
            )

        sent_prompt = mock_client.interactions.create.call_args.kwargs["input"]
        self.assertIn("directly critical of the driver", sent_prompt)
        self.assertIn("brake hard to avoid a collision", sent_prompt)
        self.assertIn("USER REVISION FEEDBACK", sent_prompt)
        self.assertIn("Mention the cyclist had to brake hard to avoid a collision.", sent_prompt)

    def test_config_does_not_load_example_yaml(self):
        cfg = load_config()
        self.assertNotEqual(str(cfg.reports_dir), "/path/to/police/reports")

    def test_env_overrides_and_custom_channel_rules(self):
        env = {
            "CARD_BACKGROUND_COLOR": "#123456",
            "CARD_TEXT_COLOR": "#EEEEEE",
            "YOUTUBE_TIMEZONE": "America/New_York",
            "YOUTUBE_DEFAULT_TAGS": "bike, safety, commuter",
            "CHANNEL_REGION": "US",
            "CHANNEL_TONE": "calm, factual tone",
            "CHANNEL_TRAFFIC_RULES": "state 3-foot passing law",
            "CHANNEL_STYLE_EXAMPLES": "Slide A||Slide B",
            "CHANNEL_EXTRA_INSTRUCTIONS": "Mention the bike lane.",
        }
        with patch.dict(os.environ, env, clear=False):
            cfg = load_config()
        self.assertEqual(cfg.video.card_background_color, "#123456")
        self.assertEqual(cfg.video.card_text_color, "#EEEEEE")
        self.assertEqual(cfg.youtube.timezone, "America/New_York")
        self.assertEqual(cfg.youtube.default_tags, ["bike", "safety", "commuter"])
        self.assertEqual(cfg.channel.region, "US")
        self.assertEqual(cfg.channel.style_examples, ["Slide A", "Slide B"])

        rules = build_copywriting_rules(require_plate=False, channel_settings=cfg.channel)
        self.assertIn("calm, factual tone", rules)
        self.assertIn("state 3-foot passing law", rules)
        self.assertIn('"Slide A"', rules)
        self.assertIn('"Slide B"', rules)
        self.assertIn("Mention the bike lane.", rules)
        self.assertIn("US vehicle registration / license plate", rules)

        default_rules = build_copywriting_rules(require_plate=True, channel_settings=ChannelSettings())
        self.assertIn("AB12 CDE", default_rules)
        self.assertIn("NEVER generalize, stereotype, or blame a whole category of road users", default_rules)

    def test_extract_pdf_incident_date_overrides_llm_year(self):
        sample_text = (
            "Date: 26 October 2021\n"
            "Incident details\n"
            "Date of the incident\n"
            "25/10/2021\n"
            "Time of the incident\n"
            "08:20\n"
        )
        self.assertEqual(_extract_pdf_incident_date(sample_text), "2021-10-25 08:20:00")
        self.assertIsNone(_extract_pdf_incident_date("No incident date header here"))

        pdf_file = Path(self.temp_dir.name) / "date_override.pdf"
        pdf_file.write_text(sample_text, encoding="utf-8")

        mock_interaction = MagicMock()
        mock_interaction.output_text = json.dumps({
            "report_reference": "REF-DATE",
            "incident_date": "2025-10-25 08:20:00",
            "video_filenames": ["CLIP_01.mp4"],
            "explanation_screens": [{"heading": "", "body_text": "AB12 CDE used a phone while driving."}],
            "suggested_youtube_title": "Phone Use - AB12 CDE",
            "suggested_youtube_description": "Recorded in October 2021.",
        })
        mock_client = MagicMock()
        mock_client.interactions.create.return_value = mock_interaction
        mock_genai_mod = types.ModuleType("google.genai")
        mock_genai_mod.Client = MagicMock(return_value=mock_client)
        mock_google_mod = types.ModuleType("google")
        mock_google_mod.genai = mock_genai_mod

        with patch.dict(sys.modules, {"google": mock_google_mod, "google.genai": mock_genai_mod}):
            parsed = parse_police_report(pdf_path=pdf_file, api_key="test-key")
        self.assertEqual(parsed.incident_date, "2021-10-25 08:20:00")


if __name__ == "__main__":
    unittest.main()
