"""Thumbnail discovery and FFmpeg frame extraction for YouTube uploads."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_MAX_THUMBNAIL_BYTES = 2 * 1024 * 1024  # YouTube 2 MB limit
_EXISTING_EXTENSIONS = (".jpg", ".jpeg", ".png")


def find_existing_thumbnail(output_dir: Path, report_ref: str) -> Optional[Path]:
    """Return an existing custom/cached thumbnail (<ref>_thumbnail.jpg/.jpeg/.png) if present."""
    for ext in _EXISTING_EXTENSIONS:
        candidate = output_dir / f"{report_ref}_thumbnail{ext}"
        if candidate.is_file() and candidate.stat().st_size > 0:
            return candidate
    return None


def _extract_jpeg_frame(
    video_path: Path,
    output_path: Path,
    seek_seconds: float,
    quality: int = 2,
) -> Path:
    """Run FFmpeg to extract a single 1280x720 JPEG frame."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{max(0.0, seek_seconds):.3f}",
        "-i", str(video_path),
        "-frames:v", "1",
        "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1",
        "-q:v", str(quality),
        str(output_path),
    ]
    logger.debug("Running thumbnail extraction: %s", " ".join(cmd))
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0 or not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError(
            f"FFmpeg thumbnail extraction failed ({res.returncode}): {res.stderr}"
        )
    return output_path


def ensure_thumbnail(
    output_dir: Path,
    report_ref: str,
    completed_video: Path,
    seek_seconds: float = 5.0,
) -> Path:
    """
    Return an existing thumbnail for report_ref, or extract a 1280x720 JPEG frame
    from completed_video (defaulting to the middle of the opening teaser).
    """
    existing = find_existing_thumbnail(output_dir, report_ref)
    if existing is not None:
        logger.debug("Using existing thumbnail: %s", existing)
        return existing

    target = output_dir / f"{report_ref}_thumbnail.jpg"
    try:
        _extract_jpeg_frame(completed_video, target, seek_seconds=seek_seconds, quality=2)
    except RuntimeError:
        if seek_seconds > 0.0:
            logger.debug("Seek at %.2fs failed (short clip?); retrying thumbnail at 0.0s.", seek_seconds)
            seek_seconds = 0.0
            _extract_jpeg_frame(completed_video, target, seek_seconds=0.0, quality=2)
        else:
            raise

    if target.stat().st_size > _MAX_THUMBNAIL_BYTES:
        logger.debug("Thumbnail exceeded 2 MB (%d bytes); re-encoding with lower quality.", target.stat().st_size)
        _extract_jpeg_frame(completed_video, target, seek_seconds=seek_seconds, quality=6)

    return target
