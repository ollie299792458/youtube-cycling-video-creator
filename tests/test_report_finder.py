import tempfile
import unittest
from pathlib import Path

from cycling_video_creator.report_finder import find_report_pdf, normalize_ref


class TestReportFinder(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.reports_dir = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_normalize_ref(self):
        self.assertEqual(normalize_ref("REF-1234_A"), "ref1234a")
        self.assertEqual(normalize_ref(" 5678-90 "), "567890")

    def test_find_by_exact_substring(self):
        pdf = self.reports_dir / "Police_Report_12345.pdf"
        pdf.touch()
        found = find_report_pdf(self.reports_dir, "12345")
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "Police_Report_12345.pdf")

    def test_find_by_normalized_name(self):
        pdf = self.reports_dir / "Report-CHS-2023-9988.pdf"
        pdf.touch()
        found = find_report_pdf(self.reports_dir, "CHS20239988")
        self.assertIsNotNone(found)
        self.assertEqual(found.name, "Report-CHS-2023-9988.pdf")

    def test_not_found(self):
        pdf = self.reports_dir / "Other_Report.pdf"
        pdf.touch()
        found = find_report_pdf(self.reports_dir, "99999")
        self.assertIsNone(found)


if __name__ == "__main__":
    unittest.main()
