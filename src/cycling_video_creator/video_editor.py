"""FFmpeg video editing pipeline for YouTube cycling videos."""

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass
class VideoProperties:
    width: int
    height: int
    duration: float
    fps: float
    has_audio: bool
    audio_sample_rate: int = 48000
    audio_channels: int = 2


def run_command(cmd: List[str]) -> subprocess.CompletedProcess:
    """Run a subprocess command and raise RuntimeError on failure."""
    logger.debug("Running: %s", " ".join(cmd))
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Command failed ({res.returncode}): {' '.join(cmd)}\nStderr: {res.stderr}")
    return res


def probe_video(video_path: Path) -> VideoProperties:
    """Probe video file with ffprobe to extract video/audio dimensions and metadata."""
    cmd = [
        "ffprobe",
        "-v", "quiet",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    res = run_command(cmd)
    data = json.loads(res.stdout)

    v_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if not v_stream:
        raise ValueError(f"No video stream found in {video_path}")

    width = int(v_stream.get("width", 1920))
    height = int(v_stream.get("height", 1080))

    # Parse frame rate
    r_frame_rate = v_stream.get("r_frame_rate", "30/1")
    try:
        num, den = map(int, r_frame_rate.split("/"))
        fps = num / den if den != 0 else 30.0
    except Exception:
        fps = 30.0

    # Parse duration
    duration = 0.0
    if "duration" in v_stream:
        duration = float(v_stream["duration"])
    elif "format" in data and "duration" in data["format"]:
        duration = float(data["format"]["duration"])

    a_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    has_audio = a_stream is not None
    audio_sample_rate = int(a_stream.get("sample_rate", 48000)) if a_stream else 48000
    audio_channels = int(a_stream.get("channels", 2)) if a_stream else 2

    return VideoProperties(
        width=width,
        height=height,
        duration=duration,
        fps=fps,
        has_audio=has_audio,
        audio_sample_rate=audio_sample_rate,
        audio_channels=audio_channels,
    )


def create_teaser_clip(
    source_video: Path,
    output_path: Path,
    incident_time: float,
    before_seconds: float = 5.0,
    after_seconds: float = 5.0,
    props: Optional[VideoProperties] = None,
    start_seconds: Optional[float] = None,
    end_seconds: Optional[float] = None,
) -> Path:
    """Extract the opening teaser clip (either explicit [start_seconds, end_seconds] or around incident_time)."""
    if props is None:
        props = probe_video(source_video)

    if start_seconds is not None and end_seconds is not None and end_seconds > start_seconds:
        start = max(0.0, start_seconds)
        total_teaser_dur = end_seconds - start
    else:
        start = max(0.0, incident_time - before_seconds)
        total_teaser_dur = before_seconds + after_seconds
    if props.duration > 0:
        total_teaser_dur = min(total_teaser_dur, max(1.0, props.duration - start))

    output_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{start:.3f}",
        "-t", f"{total_teaser_dur:.3f}",
        "-i", str(source_video),
    ]

    if not props.has_audio:
        cmd.extend([
            "-f", "lavfi",
            "-t", f"{total_teaser_dur:.3f}",
            "-i", f"anullsrc=r={props.audio_sample_rate}:cl=stereo",
        ])

    cmd.extend([
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-r", f"{props.fps:.2f}",
        "-vf", f"scale={props.width}:{props.height},setsar=1",
        "-c:a", "aac",
        "-b:a", "192k",
        "-ar", str(props.audio_sample_rate),
    ])

    if not props.has_audio:
        cmd.append("-shortest")

    cmd.append(str(output_path))
    run_command(cmd)
    return output_path


def create_card_clip(
    card_image: Path,
    output_path: Path,
    duration: float,
    props: VideoProperties,
) -> Path:
    """Convert a static card image to a video clip with silent audio matching source video properties."""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        "ffmpeg", "-y",
        "-loop", "1",
        "-t", f"{duration:.3f}",
        "-i", str(card_image),
        "-f", "lavfi",
        "-t", f"{duration:.3f}",
        "-i", f"anullsrc=r={props.audio_sample_rate}:cl=stereo",
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-r", f"{props.fps:.2f}",
        "-vf", f"scale={props.width}:{props.height},setsar=1",
        "-c:a", "aac",
        "-b:a", "192k",
        "-ar", str(props.audio_sample_rate),
        "-shortest",
        str(output_path),
    ]
    run_command(cmd)
    return output_path


def create_slow_mo_clip(
    source_video: Path,
    output_path: Path,
    incident_time: float,
    before_seconds: float = 1.5,
    after_seconds: float = 2.0,
    speed: float = 0.5,
    props: Optional[VideoProperties] = None,
) -> Path:
    """Extract a brief muted slow-motion replay around incident_time."""
    if props is None:
        props = probe_video(source_video)

    safe_speed = max(0.1, min(1.0, float(speed)))
    pts_factor = 1.0 / safe_speed

    start = max(0.0, incident_time - before_seconds)
    source_dur = before_seconds + after_seconds
    if props.duration > 0:
        source_dur = min(source_dur, max(0.5, props.duration - start))
    out_dur = source_dur * pts_factor

    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{start:.3f}",
        "-t", f"{source_dur:.3f}",
        "-i", str(source_video),
        "-f", "lavfi",
        "-t", f"{out_dur:.3f}",
        "-i", f"anullsrc=r={props.audio_sample_rate}:cl=stereo",
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-r", f"{props.fps:.2f}",
        "-vf", f"scale={props.width}:{props.height},setsar=1,setpts={pts_factor:.4f}*(PTS-STARTPTS)",
        "-c:a", "aac",
        "-b:a", "192k",
        "-ar", str(props.audio_sample_rate),
        "-shortest",
        str(output_path),
    ]
    run_command(cmd)
    return output_path


def compute_full_clip_bounds(
    duration: float,
    incident_time: float,
    max_seconds: float = 240.0,
) -> Tuple[float, float]:
    """
    Compute (start_seconds, clip_duration) to cap the full clip at max_seconds,
    centered around incident_time and clamped within [0, duration].
    Returns (0.0, duration) when max_seconds <= 0 or duration <= max_seconds.
    """
    if duration <= 0:
        return 0.0, 0.0
    if max_seconds <= 0 or duration <= max_seconds:
        return 0.0, round(duration, 3)

    center = max(0.0, min(duration, incident_time))
    half = max_seconds / 2.0
    start = max(0.0, center - half)
    if start + max_seconds > duration:
        start = max(0.0, duration - max_seconds)
    clip_dur = min(max_seconds, duration - start)
    return round(start, 3), round(clip_dur, 3)


def assemble_video(
    teaser_clip: Path,
    card_clips: List[Path],
    full_source_clip: Path,
    output_path: Path,
    props: VideoProperties,
    slow_mo_clip: Optional[Path] = None,
    full_clip_start: Optional[float] = None,
    full_clip_duration: Optional[float] = None,
) -> Path:
    """
    Concatenate all components into the final YouTube video:
    1. Incident Teaser
    2. Explanation Screen(s)
    3. Brief Slow-Mo Replay (optional)
    4. Full Clip (capped at max_full_clip_seconds if full_clip_start/full_clip_duration are set)
    """
    all_inputs = [teaser_clip] + card_clips + ([slow_mo_clip] if slow_mo_clip else []) + [full_source_clip]
    n_inputs = len(all_inputs)

    cmd = ["ffmpeg", "-y"]
    for idx, inp in enumerate(all_inputs):
        if idx == n_inputs - 1 and full_clip_duration is not None and full_clip_duration > 0:
            if full_clip_start is not None and full_clip_start > 0:
                cmd.extend(["-ss", f"{full_clip_start:.3f}"])
            cmd.extend(["-t", f"{full_clip_duration:.3f}"])
        cmd.extend(["-i", str(inp)])

    # Construct robust concat filter graph ensuring uniform resolution, SAR, and audio
    filter_complex_parts = []
    concat_stream_inputs = ""

    for i in range(n_inputs):
        # Normalize video stream (including setsar=1 so concat never fails on aspect ratio differences)
        filter_complex_parts.append(
            f"[{i}:v]scale={props.width}:{props.height},setsar=1,fps={props.fps:.2f},format=yuv420p[v{i}]"
        )
        # Normalize audio stream; synthesize silent audio if full_source_clip has no audio track
        if i == n_inputs - 1 and not props.has_audio:
            if full_clip_duration is not None and full_clip_duration > 0:
                dur = full_clip_duration
            else:
                dur = props.duration if props.duration > 0 else 1.0
            filter_complex_parts.append(
                f"anullsrc=r={props.audio_sample_rate}:cl=stereo,atrim=0:{dur:.3f},asetpts=PTS-STARTPTS[a{i}]"
            )
        else:
            filter_complex_parts.append(
                f"[{i}:a]aformat=sample_rates={props.audio_sample_rate}:channel_layouts=stereo[a{i}]"
            )
        concat_stream_inputs += f"[v{i}][a{i}]"

    concat_line = f"{concat_stream_inputs}concat=n={n_inputs}:v=1:a=1[outv][outa]"
    filter_complex_parts.append(concat_line)

    cmd.extend([
        "-filter_complex", ";".join(filter_complex_parts),
        "-map", "[outv]",
        "-map", "[outa]",
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "18",
        "-c:a", "aac",
        "-b:a", "192k",
        str(output_path),
    ])

    run_command(cmd)
    return output_path


def assemble_short_video(
    backdrop_image: Path,
    teaser_clip: Path,
    output_path: Path,
    props: VideoProperties,
    slow_mo_clip: Optional[Path] = None,
    width: int = 1080,
    height: int = 1920,
    video_y: int = 600,
    video_height: int = 608,
    bg_color: str = "#1e293b",
    max_duration: float = 59.0,
) -> Path:
    """
    Composite a 9:16 letterboxed YouTube Short onto backdrop_image using teaser_clip
    and optional slow_mo_clip, capped at max_duration seconds.
    """
    safe_video_height = max(2, (int(video_height) // 2) * 2)
    fg_clips = [teaser_clip] + ([slow_mo_clip] if slow_mo_clip else [])
    n_fg = len(fg_clips)

    cmd = ["ffmpeg", "-y", "-loop", "1", "-i", str(backdrop_image)]
    for clip in fg_clips:
        cmd.extend(["-i", str(clip)])

    filter_parts: List[str] = [
        f"[0:v]scale={width}:{height},setsar=1,fps={props.fps:.2f},format=yuv420p[bg]"
    ]
    concat_inputs = ""
    for idx in range(1, n_fg + 1):
        filter_parts.append(
            f"[{idx}:v]scale={width}:{safe_video_height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{safe_video_height}:(ow-iw)/2:(oh-ih)/2:color={bg_color},"
            f"setsar=1,fps={props.fps:.2f},format=yuv420p[v{idx}]"
        )
        filter_parts.append(
            f"[{idx}:a]aformat=sample_rates={props.audio_sample_rate}:channel_layouts=stereo[a{idx}]"
        )
        concat_inputs += f"[v{idx}][a{idx}]"

    if n_fg > 1:
        filter_parts.append(f"{concat_inputs}concat=n={n_fg}:v=1:a=1[fgv][outa]")
        fg_label = "fgv"
        a_label = "outa"
    else:
        fg_label = "v1"
        a_label = "a1"

    filter_parts.append(
        f"[bg][{fg_label}]overlay=0:{int(video_y)}:shortest=1,format=yuv420p[outv]"
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", "[outv]",
        "-map", f"[{a_label}]",
    ])
    if max_duration and max_duration > 0:
        cmd.extend(["-t", f"{max_duration:.3f}"])
    cmd.extend([
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "18",
        "-c:a", "aac",
        "-b:a", "192k",
        str(output_path),
    ])

    run_command(cmd)
    return output_path
