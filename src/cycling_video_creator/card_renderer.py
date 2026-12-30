"""Render full-screen explanation cards as images for video slides.

Visual style: solid background (default #1e293b, configurable via
CARD_BACKGROUND_COLOR / video.card_background_color) with large, clean,
horizontally and vertically centered white sans-serif text and no extra
headers, dividers, or identifying footers.
"""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import List, Optional, Tuple

from .models import ExplanationScreen, IncidentReportData


def hex_to_rgb(hex_str: str) -> Tuple[int, int, int]:
    hex_clean = hex_str.lstrip("#")
    if len(hex_clean) == 3:
        hex_clean = "".join([c * 2 for c in hex_clean])
    return int(hex_clean[0:2], 16), int(hex_clean[2:4], 16), int(hex_clean[4:6], 16)


def _find_sans_font(custom_font_path: Optional[str] = None) -> Optional[str]:
    if custom_font_path and Path(custom_font_path).expanduser().exists():
        return str(Path(custom_font_path).expanduser())
    candidate_fonts = [
        "/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "C:/Windows/Fonts/segoeui.ttf",
        "/mnt/c/Windows/Fonts/segoeui.ttf",
    ]
    for fp in candidate_fonts:
        if Path(fp).exists():
            return fp
    return None


def _wrap_slide_text(text: str, max_chars_per_line: int = 28) -> List[str]:
    """Wrap text into balanced, punchy lines suitable for centered full-screen slides."""
    lines: List[str] = []
    for paragraph in text.strip().split("\n"):
        stripped = paragraph.strip()
        if stripped:
            lines.extend(textwrap.wrap(stripped, width=max_chars_per_line))
        elif lines:
            lines.append("")
    return lines or [""]


def render_explanation_card_pillow(
    screen: ExplanationScreen,
    output_path: Path,
    width: int = 1920,
    height: int = 1080,
    report: Optional[IncidentReportData] = None,
    bg_color: str = "#1e293b",
    text_color: str = "#FFFFFF",
    accent_color: str = "#FFFFFF",
    font_path: Optional[str] = None,
) -> Path:
    """Render a minimal centered full-screen slide as a high-resolution PNG using Pillow."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (width, height), color=hex_to_rgb(bg_color))
    draw = ImageDraw.Draw(img)

    # Scale typography relative to 1080p height (~96px at 1080p)
    scale = height / 1080.0
    font_size = max(24, int(96 * scale))

    resolved_font = _find_sans_font(custom_font_path=font_path)
    if resolved_font:
        try:
            font = ImageFont.truetype(resolved_font, font_size)
        except Exception:
            font = ImageFont.load_default()
    else:
        font = ImageFont.load_default()

    # Use body_text (falling back to heading if body_text is empty)
    slide_text = (screen.body_text or screen.heading or "").strip()

    # Adjust wrap width if text is slightly longer so it stays comfortably inside margins
    max_chars = 28 if len(slide_text) <= 95 else 34
    if len(slide_text) > 120:
        font_size = max(22, int(78 * scale))
        if resolved_font:
            try:
                font = ImageFont.truetype(resolved_font, font_size)
            except Exception:
                pass
        max_chars = 38

    lines = _wrap_slide_text(slide_text, max_chars_per_line=max_chars)

    # Measure each line and compute centered vertical layout
    line_heights: List[int] = []
    line_widths: List[int] = []
    for line in lines:
        bbox = draw.textbbox((0, 0), line or "Ag", font=font)
        line_widths.append(bbox[2] - bbox[0])
        line_heights.append(bbox[3] - bbox[1])

    line_gap = int(font_size * 0.35)
    total_height = sum(line_heights) + line_gap * max(0, len(lines) - 1)
    curr_y = (height - total_height) // 2

    rgb_text = hex_to_rgb(text_color)
    for line, lw, lh in zip(lines, line_widths, line_heights):
        x = (width - lw) // 2
        draw.text((x, curr_y), line, font=font, fill=rgb_text)
        curr_y += lh + line_gap

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), format="PNG")
    return output_path


def render_explanation_cards(
    screens: List[ExplanationScreen],
    output_dir: Path,
    report: Optional[IncidentReportData] = None,
    width: int = 1920,
    height: int = 1080,
    bg_color: str = "#1e293b",
    text_color: str = "#FFFFFF",
    accent_color: str = "#FFFFFF",
    font_path: Optional[str] = None,
) -> List[Path]:
    """Render all explanation screens to PNG files."""
    rendered_paths: List[Path] = []
    output_dir.mkdir(parents=True, exist_ok=True)

    for idx, screen in enumerate(screens, start=1):
        png_path = output_dir / f"card_screen_{idx}.png"
        try:
            render_explanation_card_pillow(
                screen=screen,
                output_path=png_path,
                width=width,
                height=height,
                report=report,
                bg_color=bg_color,
                text_color=text_color,
                accent_color=accent_color,
                font_path=font_path,
            )
        except ImportError:
            render_card_ffmpeg_fallback(
                screen=screen,
                output_path=png_path,
                width=width,
                height=height,
                report=report,
                bg_color=bg_color,
                text_color=text_color,
                accent_color=accent_color,
                font_path=font_path,
            )
        rendered_paths.append(png_path)

    return rendered_paths


def render_card_ffmpeg_fallback(
    screen: ExplanationScreen,
    output_path: Path,
    width: int = 1920,
    height: int = 1080,
    report: Optional[IncidentReportData] = None,
    bg_color: str = "#1e293b",
    text_color: str = "#FFFFFF",
    accent_color: str = "#FFFFFF",
    font_path: Optional[str] = None,
) -> Path:
    """Render a minimal centered full-screen slide directly to PNG using ffmpeg drawtext."""
    import subprocess

    scale = height / 1080.0
    slide_text = (screen.body_text or screen.heading or "").strip()
    font_size = max(24, int(92 * scale)) if len(slide_text) <= 120 else max(22, int(74 * scale))
    max_chars = 28 if len(slide_text) <= 95 else 36

    def escape_ffmpeg_text(t: str) -> str:
        return (
            t.replace("\\", "\\\\")
            .replace("'", "\u2019")
            .replace(":", "\\:")
            .replace("%", "\\%")
        )

    lines = _wrap_slide_text(slide_text, max_chars_per_line=max_chars)
    line_step = int(font_size * 1.35)
    total_h = line_step * len(lines)
    start_y = (height - total_h) // 2

    resolved_font = _find_sans_font(custom_font_path=font_path)
    font_opt = f":fontfile='{resolved_font}'" if resolved_font else ""

    filters = []
    for idx, line in enumerate(lines):
        escaped = escape_ffmpeg_text(line)
        y = start_y + idx * line_step
        filters.append(
            f"drawtext=text='{escaped}'{font_opt}:fontsize={font_size}:fontcolor={text_color}:x=(w-text_w)/2:y={y}"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    vf = ",".join(filters)
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi",
        "-i", f"color=c={bg_color}:s={width}x{height}:d=0.1",
        "-vf", vf,
        "-frames:v", "1",
        "-update", "1",
        str(output_path),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return output_path
