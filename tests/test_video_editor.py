import subprocess
import tempfile
import unittest
from pathlib import Path

from cycling_video_creator.video_editor import (
    assemble_short_video,
    assemble_video,
    compute_full_clip_bounds,
    create_card_clip,
    create_slow_mo_clip,
    create_teaser_clip,
    probe_video,
)


class TestVideoEditor(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.work_dir = Path(self.temp_dir.name)

        # Generate a small 3-second test video with ffmpeg
        self.source_video = self.work_dir / "sample_ride.mp4"
        cmd = [
            "ffmpeg", "-y",
            "-t", "3",
            "-f", "lavfi",
            "-i", "testsrc=size=640x360:rate=15",
            "-t", "3",
            "-f", "lavfi",
            "-i", "anullsrc=r=44100:cl=stereo",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            str(self.source_video),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(res.returncode, 0, f"FFmpeg sample generation failed: {res.stderr}")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_probe_video(self):
        props = probe_video(self.source_video)
        self.assertEqual(props.width, 640)
        self.assertEqual(props.height, 360)
        self.assertAlmostEqual(props.fps, 15.0, delta=0.5)
        self.assertTrue(props.has_audio)
        self.assertGreaterEqual(props.duration, 2.5)

    def test_teaser_and_assembly(self):
        props = probe_video(self.source_video)

        # 1. Teaser
        teaser_path = self.work_dir / "teaser.mp4"
        create_teaser_clip(
            source_video=self.source_video,
            output_path=teaser_path,
            incident_time=1.5,
            before_seconds=0.5,
            after_seconds=0.5,
            props=props,
        )
        self.assertTrue(teaser_path.exists())
        self.assertGreater(teaser_path.stat().st_size, 0)

        # 2. Card image (using simple solid color image or svg)
        card_img = self.work_dir / "card.png"
        # Generate 1 frame PNG with ffmpeg for the test
        cmd_img = [
            "ffmpeg", "-y",
            "-f", "lavfi",
            "-i", "color=c=navy:s=640x360:d=0.1",
            "-frames:v", "1",
            str(card_img),
        ]
        subprocess.run(cmd_img, check=True)

        card_clip = self.work_dir / "card_clip.mp4"
        create_card_clip(
            card_image=card_img,
            output_path=card_clip,
            duration=1.0,
            props=props,
        )
        self.assertTrue(card_clip.exists())

        # 3. Assemble
        final_video = self.work_dir / "final_output.mp4"
        assemble_video(
            teaser_clip=teaser_path,
            card_clips=[card_clip],
            full_source_clip=self.source_video,
            output_path=final_video,
            props=props,
        )
        self.assertTrue(final_video.exists())
        self.assertGreater(final_video.stat().st_size, 0)

        final_props = probe_video(final_video)
        # Expected duration: teaser (~1s) + card (~1s) + source (~3s) = ~5s
        self.assertGreater(final_props.duration, 4.0)

    def test_silent_source_video_assembly(self):
        silent_video = self.work_dir / "silent_ride.mp4"
        cmd = [
            "ffmpeg", "-y",
            "-t", "2",
            "-f", "lavfi",
            "-i", "testsrc=size=640x360:rate=15",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            str(silent_video),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        props = probe_video(silent_video)
        self.assertFalse(props.has_audio)

        teaser_path = self.work_dir / "silent_teaser.mp4"
        create_teaser_clip(
            source_video=silent_video,
            output_path=teaser_path,
            incident_time=1.0,
            before_seconds=0.5,
            after_seconds=0.5,
            props=props,
        )
        self.assertTrue(teaser_path.exists())

        card_img = self.work_dir / "silent_card.png"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "lavfi",
                "-i", "color=c=navy:s=640x360:d=0.1",
                "-frames:v", "1",
                "-update", "1",
                str(card_img),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        card_clip = self.work_dir / "silent_card_clip.mp4"
        create_card_clip(
            card_image=card_img,
            output_path=card_clip,
            duration=1.0,
            props=props,
        )

        final_video = self.work_dir / "silent_final.mp4"
        assemble_video(
            teaser_clip=teaser_path,
            card_clips=[card_clip],
            full_source_clip=silent_video,
            output_path=final_video,
            props=props,
        )
        self.assertTrue(final_video.exists())
        final_props = probe_video(final_video)
        self.assertTrue(final_props.has_audio)
        self.assertGreater(final_props.duration, 3.0)

    def test_create_slow_mo_clip_and_assemble(self):
        props = probe_video(self.source_video)

        teaser_path = self.work_dir / "slo_teaser.mp4"
        create_teaser_clip(
            source_video=self.source_video,
            output_path=teaser_path,
            incident_time=1.5,
            before_seconds=0.5,
            after_seconds=0.5,
            props=props,
        )

        card_img = self.work_dir / "slo_card.png"
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=navy:s=640x360:d=0.1",
                "-frames:v", "1", "-update", "1", str(card_img),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        card_clip = self.work_dir / "slo_card_clip.mp4"
        create_card_clip(card_image=card_img, output_path=card_clip, duration=1.0, props=props)

        slow_mo_clip = self.work_dir / "slo_replay.mp4"
        create_slow_mo_clip(
            source_video=self.source_video,
            output_path=slow_mo_clip,
            incident_time=1.5,
            before_seconds=0.5,
            after_seconds=0.5,
            speed=0.5,
            props=props,
        )
        slo_props = probe_video(slow_mo_clip)
        # 1.0s source at 0.5x speed -> ~2.0s slow-mo clip
        self.assertGreater(slo_props.duration, 1.7)
        self.assertTrue(slo_props.has_audio)

        final_video = self.work_dir / "slo_final.mp4"
        assemble_video(
            teaser_clip=teaser_path,
            card_clips=[card_clip],
            full_source_clip=self.source_video,
            output_path=final_video,
            props=props,
            slow_mo_clip=slow_mo_clip,
        )
        final_props = probe_video(final_video)
        # teaser (~1s) + card (~1s) + slow_mo (~2s) + full (~3s) = ~7s
        self.assertGreater(final_props.duration, 6.0)

    def test_compute_full_clip_bounds_and_trimmed_assembly(self):
        # Under limit -> unchanged
        self.assertEqual(compute_full_clip_bounds(180.0, 90.0, max_seconds=240.0), (0.0, 180.0))
        # Centered around incident (e.g. 600.0s clip, incident at 300.0s -> [180.0, 240.0])
        self.assertEqual(compute_full_clip_bounds(600.0, 300.0, max_seconds=240.0), (180.0, 240.0))
        # Near start -> clamped at 0.0
        self.assertEqual(compute_full_clip_bounds(600.0, 40.0, max_seconds=240.0), (0.0, 240.0))
        # Near end -> clamped at duration - 240
        self.assertEqual(compute_full_clip_bounds(600.0, 560.0, max_seconds=240.0), (360.0, 240.0))
        # Disabled (max_seconds=0)
        self.assertEqual(compute_full_clip_bounds(600.0, 300.0, max_seconds=0.0), (0.0, 600.0))

        # Verify assemble_video trims full_source_clip to full_clip_duration
        props = probe_video(self.source_video)
        teaser_path = self.work_dir / "trim_teaser.mp4"
        create_teaser_clip(
            source_video=self.source_video,
            output_path=teaser_path,
            incident_time=1.5,
            before_seconds=0.5,
            after_seconds=0.5,
            props=props,
        )
        card_img = self.work_dir / "trim_card.png"
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=navy:s=640x360:d=0.1",
                "-frames:v", "1", "-update", "1", str(card_img),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        card_clip = self.work_dir / "trim_card_clip.mp4"
        create_card_clip(card_image=card_img, output_path=card_clip, duration=1.0, props=props)

        trimmed_final = self.work_dir / "trimmed_final.mp4"
        assemble_video(
            teaser_clip=teaser_path,
            card_clips=[card_clip],
            full_source_clip=self.source_video,
            output_path=trimmed_final,
            props=props,
            full_clip_start=1.0,
            full_clip_duration=1.0,
        )
        trimmed_props = probe_video(trimmed_final)
        # teaser (~1s) + card (~1s) + trimmed full (~1s) = ~3s (strictly less than untrimmed ~5s)
        self.assertGreater(trimmed_props.duration, 2.4)
        self.assertLess(trimmed_props.duration, 3.8)


    def test_assemble_short_video_with_and_without_slow_mo_and_cap(self):
        props = probe_video(self.source_video)
        teaser_path = self.work_dir / "short_teaser.mp4"
        create_teaser_clip(
            source_video=self.source_video,
            output_path=teaser_path,
            incident_time=1.5,
            before_seconds=0.5,
            after_seconds=0.5,
            props=props,
        )
        slow_mo_path = self.work_dir / "short_slo.mp4"
        create_slow_mo_clip(
            source_video=self.source_video,
            output_path=slow_mo_path,
            incident_time=1.5,
            before_seconds=0.5,
            after_seconds=0.5,
            speed=0.5,
            props=props,
        )
        backdrop_path = self.work_dir / "short_bg.png"
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=#1e293b:s=1080x1920:d=0.1",
                "-frames:v", "1", "-update", "1", str(backdrop_path),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        out_slo = self.work_dir / "short_with_slo.mp4"
        assemble_short_video(
            backdrop_image=backdrop_path,
            teaser_clip=teaser_path,
            slow_mo_clip=slow_mo_path,
            output_path=out_slo,
            props=props,
            width=1080,
            height=1920,
            video_y=600,
            video_height=608,
            max_duration=59.0,
        )
        slo_props = probe_video(out_slo)
        self.assertEqual(slo_props.width, 1080)
        self.assertEqual(slo_props.height, 1920)
        self.assertTrue(slo_props.has_audio)
        self.assertGreater(slo_props.duration, 2.5)

        out_cap = self.work_dir / "short_capped.mp4"
        assemble_short_video(
            backdrop_image=backdrop_path,
            teaser_clip=teaser_path,
            slow_mo_clip=None,
            output_path=out_cap,
            props=props,
            width=1080,
            height=1920,
            video_y=600,
            video_height=608,
            max_duration=0.8,
        )
        cap_props = probe_video(out_cap)
        self.assertEqual(cap_props.width, 1080)
        self.assertEqual(cap_props.height, 1920)
        self.assertLessEqual(cap_props.duration, 1.0)


if __name__ == "__main__":
    unittest.main()
