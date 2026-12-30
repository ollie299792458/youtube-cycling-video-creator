import json
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

from cycling_video_creator.config import AppConfig
from cycling_video_creator.review_server import ReviewAppContext, make_handler


class TestReviewServer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)
        self.output_dir = self.work / "output"
        self.videos_dir = self.work / "videos"
        self.output_dir.mkdir()
        self.videos_dir.mkdir()
        self.review_state_file = self.work / "Backups" / "video_review_state.json"

        self.clip = self.videos_dir / "20250615_clip.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y", "-t", "2",
                "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                "-t", "2", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                str(self.clip),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        self.meta_path = self.output_dir / "20250615_clip_metadata.json"
        self.meta_path.write_text(
            json.dumps({
                "report_reference": "20250615_clip",
                "source_type": "inferred_video",
                "review_status": "needs_review",
                "source_video": str(self.clip),
                "video_filenames": [self.clip.name],
                "incident_timestamp": 1.0,
                "explanation_screens": [{"heading": "", "body_text": "Initial draft"}],
                "suggested_youtube_title": "Draft Title",
                "suggested_youtube_description": "Draft Desc",
            }),
            encoding="utf-8",
        )

        cfg = AppConfig(
            videos_dir=self.videos_dir,
            output_dir=self.output_dir,
            gemini_api_key="fake-key",
        )
        cfg.video.card_background_color = "#223344"
        cfg.video.card_text_color = "#FAFAFA"
        cfg.review.state_file = self.review_state_file
        self.ctx = ReviewAppContext(cfg=cfg)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.ctx))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.ctx.shutdown()
        self.tmp.cleanup()

    def test_list_get_save_generate_and_range_stream(self):
        base = f"http://127.0.0.1:{self.port}"

        # 0. Public UI config endpoint returns only card styling
        with urllib.request.urlopen(f"{base}/api/config") as resp:
            ui_cfg = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(
            ui_cfg,
            {"card_background_color": "#223344", "card_text_color": "#FAFAFA"},
        )

        # 1. List items
        with urllib.request.urlopen(f"{base}/api/items?status=needs_review") as resp:
            items = json.loads(resp.read().decode("utf-8"))["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["clip_id"], "20250615_clip")

        # 2. Range video request returns 206 Partial Content
        req = urllib.request.Request(f"{base}/api/items/20250615_clip/video", headers={"Range": "bytes=0-1023"})
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 206)
            self.assertEqual(len(resp.read()), 1024)

        # 3. Generate copy from notes (mocked Gemini)
        fake_resp = MagicMock()
        fake_resp.output_text = json.dumps({
            "vehicle_registration": "AB12 CDE",
            "explanation_screens": [{"heading": "", "body_text": "AB12 CDE cut straight across."}],
            "suggested_youtube_title": "Left Hook - AB12 CDE",
            "suggested_youtube_description": "Recorded in June 2025.",
        })
        fake_client = MagicMock()
        fake_client.interactions.create.return_value = fake_resp
        with patch("google.genai.Client", return_value=fake_client):
            gen_req = urllib.request.Request(
                f"{base}/api/items/20250615_clip/generate",
                data=json.dumps({"user_notes": "Car cut across", "inspect_frames": False}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(gen_req) as resp:
                gen_data = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(gen_data["vehicle_registration"], "AB12 CDE")

        # 4. Save & approve -> updates metadata JSON and cloud-synced backup state file
        save_req = urllib.request.Request(
            f"{base}/api/items/20250615_clip/save",
            data=json.dumps({
                "review_status": "approved",
                "user_notes": "Car cut across",
                "vehicle_registration": "AB12 CDE",
                "suggested_youtube_title": "Left Hook - AB12 CDE",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(save_req) as resp:
            saved = json.loads(resp.read().decode("utf-8"))["metadata"]
        self.assertEqual(saved["review_status"], "approved")
        self.assertTrue(self.review_state_file.is_file())
        backup_state = json.loads(self.review_state_file.read_text(encoding="utf-8"))
        self.assertEqual(backup_state["20250615_clip"]["review_status"], "approved")

        # 5. Path traversal / unknown ID rejected
        with self.assertRaises(urllib.error.HTTPError) as ctx_err:
            urllib.request.urlopen(f"{base}/api/items/..%2Fsecret")
        self.assertIn(ctx_err.exception.code, (400, 404))

    def test_security_rejects_non_video_source_and_sibling_prefix_static_path(self):
        secret_file = self.work / "secret.txt"
        secret_file.write_text("top-secret", encoding="utf-8")
        self.assertIsNone(self.ctx.resolve_source_video({"source_video": str(secret_file)}))

        dist_dir = self.work / "dist"
        dist_dir.mkdir()
        (dist_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")
        sibling_dir = self.work / "dist_secret"
        sibling_dir.mkdir()
        (sibling_dir / "leak.txt").write_text("do-not-serve", encoding="utf-8")

        self.ctx.web_dist_dir = dist_dir
        base = f"http://127.0.0.1:{self.port}"
        with urllib.request.urlopen(f"{base}/../dist_secret/leak.txt") as resp:
            body = resp.read().decode("utf-8")
        self.assertEqual(body, "<html>ok</html>")


if __name__ == "__main__":
    unittest.main()
