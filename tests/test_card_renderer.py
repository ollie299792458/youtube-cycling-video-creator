import tempfile
import unittest
from pathlib import Path

from cycling_video_creator.card_renderer import (
    compute_short_layout,
    hex_to_rgb,
    render_explanation_cards,
    render_short_backdrop,
    render_short_backdrop_ffmpeg_fallback,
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

    def test_short_layout_geometry(self):
        layout = compute_short_layout(1080, 1920)
        self.assertEqual(layout.video_width, 1080)
        self.assertEqual(layout.video_height, 608)
        self.assertEqual(layout.video_height % 2, 0)
        # Top box ends strictly above video; bottom box starts below video and ends above CTA pill
        self.assertLess(layout.top_box[1] + layout.top_box[3], layout.video_y)
        self.assertGreater(layout.bottom_box[1], layout.video_y + layout.video_height)
        self.assertLess(layout.bottom_box[1] + layout.bottom_box[3], layout.cta_y)
        self.assertLessEqual(layout.cta_y + 56, int(1920 * 0.82))

    def test_render_short_backdrop_variants(self):
        # 1-slide with default CTA pill
        one_path, _ = render_short_backdrop(
            screens=[ExplanationScreen(heading="", body_text="AB12 CDE drove the wrong way down a one-way street.")],
            output_path=self.out_dir / "short_1.png",
        )
        self.assertTrue(one_path.exists())
        self.assertGreater(one_path.stat().st_size, 0)

        # 2-slide
        two_path, _ = render_short_backdrop(
            screens=[
                ExplanationScreen(heading="", body_text="AB12 CDE drove the wrong way down a one-way street."),
                ExplanationScreen(heading="", body_text="Traffic signs and road markings apparently do not apply."),
            ],
            output_path=self.out_dir / "short_2.png",
        )
        self.assertTrue(two_path.exists())
        self.assertGreater(two_path.stat().st_size, 0)

        # Very long text triggers auto-shrink
        long_text = " ".join(["This driver ignored every single sign and marking on the road."] * 6)
        long_path, _ = render_short_backdrop(
            screens=[
                ExplanationScreen(heading="", body_text=long_text),
                ExplanationScreen(heading="", body_text=long_text),
            ],
            output_path=self.out_dir / "short_long.png",
        )
        self.assertTrue(long_path.exists())
        self.assertGreater(long_path.stat().st_size, 0)

        # Without CTA pill
        no_cta_path, _ = render_short_backdrop(
            screens=[ExplanationScreen(heading="", body_text="AB12 CDE passed far too close.")],
            output_path=self.out_dir / "short_no_cta.png",
            cta_text="",
        )
        self.assertTrue(no_cta_path.exists())
        self.assertGreater(no_cta_path.stat().st_size, 0)

        # FFmpeg fallback
        ff_path, ff_layout = render_short_backdrop_ffmpeg_fallback(
            screens=[
                ExplanationScreen(heading="", body_text="AB12 CDE passed far too close."),
                ExplanationScreen(heading="", body_text="Rule 163 says leave at least 1.5 metres."),
            ],
            output_path=self.out_dir / "short_ff.png",
        )
        self.assertTrue(ff_path.exists())
        self.assertEqual(ff_layout.width, 1080)
        self.assertEqual(ff_layout.height, 1920)
        self.assertGreater(ff_path.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
