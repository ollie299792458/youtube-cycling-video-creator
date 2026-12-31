"""Render full-screen explanation cards as images for video slides.

Visual style: solid background (default #1e293b, configurable via
CARD_BACKGROUND_COLOR / video.card_background_color) with large, clean,
horizontally and vertically centered white sans-serif text and no extra
headers, dividers, or identifying footers.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from .models import ExplanationScreen, IncidentReportData


@dataclass
class ShortLayout:
    width: int
    height: int
    video_width: int
    video_height: int
    video_y: int
    top_box: Tuple[int, int, int, int]     # (x, y, w, h)
    bottom_box: Tuple[int, int, int, int]  # (x, y, w, h)
    cta_y: int                             # Top y coordinate of bottom CTA pill


def compute_short_layout(width: int = 1080, height: int = 1920) -> ShortLayout:
    """Compute 9:16 letterbox geometry keeping text and CTA pill inside YouTube Shorts safe zones."""
    video_width = width
    video_height = ((int(round(width * 9 / 16))) // 2) * 2
    video_y = int(round(height * 0.3125))          # 600 at 1920 -> video spans 600..1208
    pad_x = int(width * 0.067)                     # 72 at 1080
    top_y = int(round(height * 0.078125))          # 150 at 1920
    gap = int(round(height * 0.0135))              # 26 at 1920
    cta_y = int(round(height * 0.778))             # 1494 at 1920 -> ~56px pill spans 1494..1550
    bottom_limit = cta_y - gap                     # 1468 at 1920

    top_h = max(1, video_y - top_y - gap)          # 424 at 1920 (y = 150..574)
    bottom_y = video_y + video_height + gap        # 1234 at 1920
    bottom_h = max(1, bottom_limit - bottom_y)     # 234 at 1920 (y = 1234..1468)

    return ShortLayout(
        width=width,
        height=height,
        video_width=video_width,
        video_height=video_height,
        video_y=video_y,
        top_box=(pad_x, top_y, max(1, width - 2 * pad_x), top_h),
        bottom_box=(pad_x, bottom_y, max(1, width - 2 * pad_x), bottom_h),
        cta_y=cta_y,
    )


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


def _split_short_texts(screens: List[ExplanationScreen]) -> Tuple[str, str]:
    """Return (top_text, bottom_text) for a 9:16 Short backdrop."""
    texts = [(s.body_text or s.heading or "").strip() for s in screens]
    texts = [t for t in texts if t]
    if not texts:
        return "", ""
    if len(texts) == 1:
        return texts[0], ""
    if len(texts) == 2:
        return texts[0], texts[1]
    return texts[0], " ".join(texts[1:])


def _fit_text_in_box_pillow(
    draw,
    text: str,
    box: Tuple[int, int, int, int],
    font_path: Optional[str],
    initial_font_size: int,
    min_font_size: int = 20,
):
    """Find largest font size and balanced line wrapping that fits strictly inside box."""
    from PIL import ImageFont

    _, _, box_w, box_h = box
    font_size = max(min_font_size, initial_font_size)

    def load_font(sz: int):
        if font_path:
            try:
                return ImageFont.truetype(font_path, sz)
            except Exception:
                return ImageFont.load_default()
        return ImageFont.load_default()

    while font_size >= min_font_size:
        font = load_font(font_size)
        sample_bbox = draw.textbbox((0, 0), "abcdefghijklmnopqrstuvwxyz", font=font)
        avg_char_w = max(1.0, (sample_bbox[2] - sample_bbox[0]) / 26.0)
        max_chars = max(8, int(box_w / avg_char_w))
        lines = _wrap_slide_text(text, max_chars_per_line=max_chars)

        line_widths: List[int] = []
        line_heights: List[int] = []
        for line in lines:
            bbox = draw.textbbox((0, 0), line or "Ag", font=font)
            line_widths.append(bbox[2] - bbox[0])
            line_heights.append(bbox[3] - bbox[1])

        line_gap = max(4, int(font_size * 0.28))
        total_h = sum(line_heights) + line_gap * max(0, len(lines) - 1)
        max_w = max(line_widths) if line_widths else 0

        if max_w <= box_w and total_h <= box_h:
            return font, lines, line_widths, line_heights, line_gap, total_h
        if font_size == min_font_size:
            return font, lines, line_widths, line_heights, line_gap, total_h
        font_size = max(min_font_size, font_size - 4)

    font = load_font(min_font_size)
    return font, [text], [box_w], [min_font_size], 4, min_font_size


def render_short_backdrop_pillow(
    screens: List[ExplanationScreen],
    output_path: Path,
    width: int = 1080,
    height: int = 1920,
    bg_color: str = "#1e293b",
    text_color: str = "#FFFFFF",
    font_path: Optional[str] = None,
    cta_text: str = "Click to my channel to see full video",
    cta_bg_color: str = "#CC0000",
) -> Tuple[Path, ShortLayout]:
    """Render a 9:16 letterbox backdrop with Slide 1 on top, Slide 2 below, and optional CTA pill."""
    from PIL import Image, ImageDraw, ImageFont

    layout = compute_short_layout(width=width, height=height)
    img = Image.new("RGB", (width, height), color=hex_to_rgb(bg_color))
    draw = ImageDraw.Draw(img)
    resolved_font = _find_sans_font(custom_font_path=font_path)
    rgb_text = hex_to_rgb(text_color)

    top_text, bottom_text = _split_short_texts(screens)
    scale = height / 1920.0
    base_font_size = max(20, int(54 * scale))

    for text, box in ((top_text, layout.top_box), (bottom_text, layout.bottom_box)):
        if not text:
            continue
        bx, by, bw, bh = box
        font, lines, line_widths, line_heights, line_gap, total_h = _fit_text_in_box_pillow(
            draw=draw,
            text=text,
            box=box,
            font_path=resolved_font,
            initial_font_size=base_font_size,
            min_font_size=max(16, int(24 * scale)),
        )
        curr_y = by + max(0, (bh - total_h) // 2)
        for line, lw, lh in zip(lines, line_widths, line_heights):
            x = bx + (bw - lw) // 2
            draw.text((x, curr_y), line, font=font, fill=rgb_text)
            curr_y += lh + line_gap

    clean_cta = (cta_text or "").strip()
    if clean_cta:
        cta_font_size = max(16, int(30 * scale))
        if resolved_font:
            try:
                cta_font = ImageFont.truetype(resolved_font, cta_font_size)
            except Exception:
                cta_font = ImageFont.load_default()
        else:
            cta_font = ImageFont.load_default()
        bbox = draw.textbbox((0, 0), clean_cta, font=cta_font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        pad_h = max(10, int(28 * scale))
        pad_v = max(6, int(12 * scale))
        pill_w = tw + 2 * pad_h
        pill_h = th + 2 * pad_v
        pill_x0 = (width - pill_w) // 2
        pill_y0 = layout.cta_y
        pill_x1 = pill_x0 + pill_w
        pill_y1 = pill_y0 + pill_h
        draw.rounded_rectangle(
            [pill_x0, pill_y0, pill_x1, pill_y1],
            radius=pill_h // 2,
            fill=hex_to_rgb(cta_bg_color),
        )
        text_x = pill_x0 + (pill_w - tw) // 2 - bbox[0]
        text_y = pill_y0 + (pill_h - th) // 2 - bbox[1]
        draw.text((text_x, text_y), clean_cta, font=cta_font, fill=rgb_text)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(output_path), format="PNG")
    return output_path, layout


def render_short_backdrop_ffmpeg_fallback(
    screens: List[ExplanationScreen],
    output_path: Path,
    width: int = 1080,
    height: int = 1920,
    bg_color: str = "#1e293b",
    text_color: str = "#FFFFFF",
    font_path: Optional[str] = None,
    cta_text: str = "Click to my channel to see full video",
    cta_bg_color: str = "#CC0000",
) -> Tuple[Path, ShortLayout]:
    """Render a 9:16 letterbox backdrop directly to PNG using ffmpeg drawtext."""
    import subprocess

    layout = compute_short_layout(width=width, height=height)
    top_text, bottom_text = _split_short_texts(screens)
    scale = height / 1920.0
    resolved_font = _find_sans_font(custom_font_path=font_path)
    font_opt = f":fontfile='{resolved_font}'" if resolved_font else ""

    def escape_ffmpeg_text(t: str) -> str:
        return (
            t.replace("\\", "\\\\")
            .replace("'", "\u2019")
            .replace(":", "\\:")
            .replace("%", "\\%")
        )

    filters: List[str] = []
    for text, box in ((top_text, layout.top_box), (bottom_text, layout.bottom_box)):
        if not text:
            continue
        bx, by, bw, bh = box
        font_size = max(16, int(52 * scale))
        while font_size >= max(14, int(24 * scale)):
            avg_char_w = max(1.0, font_size * 0.56)
            max_chars = max(8, int(bw / avg_char_w))
            lines = _wrap_slide_text(text, max_chars_per_line=max_chars)
            line_step = int(font_size * 1.28)
            total_h = line_step * len(lines)
            if total_h <= bh or font_size <= max(14, int(24 * scale)):
                break
            font_size -= 4

        start_y = by + max(0, (bh - total_h) // 2)
        for idx, line in enumerate(lines):
            escaped = escape_ffmpeg_text(line)
            y = start_y + idx * line_step
            filters.append(
                f"drawtext=text='{escaped}'{font_opt}:fontsize={font_size}:fontcolor={text_color}:x=(w-text_w)/2:y={y}"
            )

    clean_cta = (cta_text or "").strip()
    if clean_cta:
        cta_font_size = max(16, int(30 * scale))
        est_text_w = int(len(clean_cta) * cta_font_size * 0.54)
        pill_w = min(width - 40, est_text_w + int(56 * scale))
        pill_h = int(56 * scale)
        pill_x = (width - pill_w) // 2
        pill_y = layout.cta_y
        text_y = pill_y + (pill_h - cta_font_size) // 2
        filters.append(
            f"drawbox=x={pill_x}:y={pill_y}:w={pill_w}:h={pill_h}:color={cta_bg_color}@1.0:t=fill"
        )
        filters.append(
            f"drawtext=text='{escape_ffmpeg_text(clean_cta)}'{font_opt}:fontsize={cta_font_size}:fontcolor={text_color}:x=(w-text_w)/2:y={text_y}"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi",
        "-i", f"color=c={bg_color}:s={width}x{height}:d=0.1",
    ]
    if filters:
        cmd.extend(["-vf", ",".join(filters)])
    cmd.extend(["-frames:v", "1", "-update", "1", str(output_path)])
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return output_path, layout


def render_short_backdrop(
    screens: List[ExplanationScreen],
    output_path: Path,
    width: int = 1080,
    height: int = 1920,
    bg_color: str = "#1e293b",
    text_color: str = "#FFFFFF",
    font_path: Optional[str] = None,
    cta_text: str = "Click to my channel to see full video",
    cta_bg_color: str = "#CC0000",
) -> Tuple[Path, ShortLayout]:
    """Render a 9:16 letterbox backdrop PNG and return (path, layout)."""
    try:
        return render_short_backdrop_pillow(
            screens=screens,
            output_path=output_path,
            width=width,
            height=height,
            bg_color=bg_color,
            text_color=text_color,
            font_path=font_path,
            cta_text=cta_text,
            cta_bg_color=cta_bg_color,
        )
    except ImportError:
        return render_short_backdrop_ffmpeg_fallback(
            screens=screens,
            output_path=output_path,
            width=width,
            height=height,
            bg_color=bg_color,
            text_color=text_color,
            font_path=font_path,
            cta_text=cta_text,
            cta_bg_color=cta_bg_color,
        )
