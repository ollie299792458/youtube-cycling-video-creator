import tempfile
import unittest
from pathlib import Path

from cycling_video_creator.card_renderer import (
    hex_to_rgb,
    render_explanation_cards,
)
from cycling_video_creator.models import ExplanationScreen, IncidentReportData


class TestCardRenderer(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.out_dir = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_hex_to_rgb(self):
        self.assertEqual(hex_to_rgb("#FFFFFF"), (255, 255, 255))
        self.assertEqual(hex_to_rgb("#161822"), (22, 24, 34))
        self.assertEqual(hex_to_rgb("#F00"), (255, 0, 0))

    def test_render_cards(self):
        screens = [
            ExplanationScreen(
                heading="The Incident",
                body_text="Driver passed dangerously close on High Street without allowing safe passing distance.",
            ),
            ExplanationScreen(
                heading="Highway Code Breach",
                body_text="Rule 163 requires drivers to leave at least 1.5 metres of clearance when overtaking cyclists.",
            ),
        ]
        report = IncidentReportData(
            report_reference="TEST-001",
            incident_date="2024-05-10",
            location="High Street",
            vehicle_registration="AB12 CDE",
            explanation_screens=screens,
        )

        card_paths = render_explanation_cards(
            screens=screens,
            output_dir=self.out_dir,
            report=report,
            width=1280,
            height=720,
        )

        self.assertEqual(len(card_paths), 2)
        for p in card_paths:
            self.assertTrue(p.exists())
            self.assertGreater(p.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
