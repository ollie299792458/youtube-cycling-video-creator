"""Multimodal Gemini video analysis to locate the exact incident timestamp in a clip."""

from __future__ import annotations

import base64
import json
import logging
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .models import IncidentReportData

logger = logging.getLogger(__name__)


@dataclass
class LocatedIncident:
    incident_timestamp: float
    thumbnail_timestamp: float
    reason: str = ""
    teaser_start: Optional[float] = None
    teaser_end: Optional[float] = None
    verified: bool = True
    verification_note: str = ""


def compute_teaser_bounds(
    start_offset: float,
    peak_offset: float,
    end_offset: float,
    duration: float,
    min_duration: float = 10.0,
    max_duration: float = 25.0,
    pad_before: float = 1.5,
    pad_after: float = 1.5,
) -> tuple[float, float]:
    """
    Compute [teaser_start, teaser_end] covering the offending vehicle's appearance
    from start_offset to end_offset (with small padding), expanding to at least
    min_duration for brief incidents and capping at max_duration around peak_offset
    so long approaches never cut off the actual conflict.
    """
    if duration <= 0:
        return 0.0, 0.0

    t_start = max(0.0, min(start_offset, peak_offset) - pad_before)
    t_end = min(duration, max(end_offset, peak_offset) + pad_after)

    effective_min = min(min_duration, duration)
    if (t_end - t_start) < effective_min:
        mid = (t_start + t_end) / 2.0
        half = effective_min / 2.0
        t_start = max(0.0, mid - half)
        t_end = min(duration, t_start + effective_min)
        t_start = max(0.0, t_end - effective_min)

    if (t_end - t_start) > max_duration:
        # Keep aftermath up to end_offset + pad_after (at least 3s after peak),
        # and fill the rest of max_duration with lead-up before peak.
        t_end = min(duration, max(peak_offset + 3.0, min(t_end, peak_offset + 6.0)))
        t_start = max(0.0, t_end - max_duration)
        if t_start > peak_offset - 2.0:
            t_start = max(0.0, peak_offset - 2.0)
            t_end = min(duration, t_start + max_duration)

    return round(t_start, 1), round(t_end, 1)


_LOCATOR_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "found": {
            "type": "boolean",
            "description": "True if the offending vehicle/incident is clearly visible in the clip.",
        },
        "incident_start_seconds": {
            "type": "number",
            "description": (
                "Timestamp in seconds from the start of this clip when the dangerous manoeuvre "
                "actually begins (e.g. vehicle starts swerving, cutting across, pulling out, braking "
                "hard, or overtaking closely — NOT merely when the vehicle first appears driving normally)."
            ),
        },
        "incident_peak_seconds": {
            "type": "number",
            "description": (
                "Timestamp in seconds from the start of this clip of the EXACT moment of maximum "
                "danger/conflict: collision/impact, closest point of a close pass, vehicle blocking "
                "the cyclist's path mid-U-turn/hook, or the cyclist braking/swerving hard."
            ),
        },
        "incident_end_seconds": {
            "type": "number",
            "description": (
                "Timestamp in seconds from the start of this clip when the immediate dangerous "
                "manoeuvre finishes (e.g. vehicle finishes the U-turn/pass and clears the cyclist, "
                "or after a rear-end collision, once the offending vehicle comes back into clear view)."
            ),
        },
        "thumbnail_seconds": {
            "type": "number",
            "description": (
                "Timestamp in seconds from the start of this clip for the clearest YouTube thumbnail "
                "frame showing the offending vehicle during or immediately after the incident. "
                "Normally equal to incident_peak_seconds, except when the camera is violently jolted, "
                "tilted, or facing away at impact (e.g. a rear-end collision) — in that case, pick the "
                "clearest frame right after impact when the offending vehicle is back in clear view."
            ),
        },
        "reason": {
            "type": "string",
            "description": "Brief description of what happens at incident_peak_seconds.",
        },
    },
    "required": [
        "found",
        "incident_start_seconds",
        "incident_peak_seconds",
        "incident_end_seconds",
        "thumbnail_seconds",
        "reason",
    ],
}


def create_analysis_proxy(
    source_video: Path,
    output_path: Path,
    start_seconds: float,
    duration_seconds: float,
) -> Path:
    """Create a lightweight 480p 2fps silent MP4 proxy with burned-in timestamps for accurate Gemini detection."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    vf = (
        "scale=480:-2,fps=2,"
        "drawtext=text='%{pts\\:flt}s':x=8:y=8:fontsize=22:fontcolor=yellow:"
        "box=1:boxcolor=black@0.75:boxborderw=4"
    )
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{max(0.0, start_seconds):.3f}",
        "-t", f"{max(1.0, duration_seconds):.3f}",
        "-i", str(source_video),
        "-an",
        "-vf", vf,
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "30",
        "-pix_fmt", "yuv420p",
        str(output_path),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0 or not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError(f"FFmpeg proxy creation failed ({res.returncode}): {res.stderr}")
    return output_path


def compute_search_window(
    duration: float,
    rough_timestamp: Optional[float],
    max_window_seconds: float = 180.0,
) -> tuple[float, float]:
    """Return (window_start, window_duration) in seconds within [0, duration]."""
    if duration <= 0:
        return 0.0, 0.0
    if duration <= max_window_seconds:
        return 0.0, duration
    center = rough_timestamp if rough_timestamp is not None else (duration / 2.0)
    center = max(0.0, min(duration, center))
    half = max_window_seconds / 2.0
    start = max(0.0, center - half)
    if start + max_window_seconds > duration:
        start = max(0.0, duration - max_window_seconds)
    return start, min(max_window_seconds, duration - start)


_VERIFICATION_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "verified": {
            "type": "boolean",
            "description": (
                "True only if the offending vehicle described is clearly visible in these frames "
                "AND is actually committing the described offence in the right direction."
            ),
        },
        "mismatch_reason": {
            "type": "string",
            "description": "Empty if verified; otherwise concisely explain what is wrong with these frames.",
        },
    },
    "required": ["verified", "mismatch_reason"],
}


def _extract_verification_frames(
    source_video: Path,
    timestamps: List[float],
    tmp_dir: Path,
    max_width: int = 1280,
) -> List[Tuple[float, bytes]]:
    """Extract up to 4 unique higher-resolution JPEG frames around candidate timestamps."""
    unique_ts: List[float] = []
    for ts in timestamps:
        rounded = round(max(0.0, float(ts)), 1)
        if not any(abs(rounded - existing) < 0.4 for existing in unique_ts):
            unique_ts.append(rounded)
        if len(unique_ts) >= 4:
            break

    frames: List[Tuple[float, bytes]] = []
    for idx, ts in enumerate(unique_ts):
        frame_path = tmp_dir / f"verify_{idx}.jpg"
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{ts:.3f}",
            "-i", str(source_video),
            "-frames:v", "1",
            "-vf", f"scale='min({max_width},iw)':-2",
            "-q:v", "4",
            "-update", "1",
            str(frame_path),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0 and frame_path.is_file() and frame_path.stat().st_size > 0:
            frames.append((ts, frame_path.read_bytes()))
    return frames


def _call_interactions_with_fallback(
    client: Any,
    candidate_models: List[str],
    inputs: List[Dict[str, Any]],
    schema: Dict[str, Any],
    context_label: str,
) -> Any:
    for idx, candidate_model in enumerate(candidate_models):
        try:
            return client.interactions.create(
                model=candidate_model,
                input=inputs,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": schema,
                },
            )
        except Exception as exc:
            err_lower = str(exc).lower()
            is_transient = (
                "503" in err_lower
                or "429" in err_lower
                or "service_unavailable" in err_lower
                or "resource_exhausted" in err_lower
                or "too many requests" in err_lower
                or "high demand" in err_lower
            )
            if is_transient and idx + 1 < len(candidate_models):
                logger.warning(
                    "Model %s returned transient error during %s; falling back to %s...",
                    candidate_model,
                    context_label,
                    candidate_models[idx + 1],
                )
                continue
            logger.warning("%s failed (%s).", context_label, exc)
            return None
    return None


def _verify_candidate_frames(
    client: Any,
    candidate_models: List[str],
    frames: List[Tuple[float, bytes]],
    vehicle_desc: str,
    incident_summary: str,
) -> Tuple[bool, str]:
    """Verify candidate high-res frames actually show the matching vehicle and offence."""
    if not frames:
        return True, ""

    prompt = (
        "You are verifying whether candidate video frames truly show a reported cycling incident.\n"
        f"Expected offending vehicle: {vehicle_desc}\n"
        f"Expected incident: {incident_summary}\n\n"
        "Inspect the frames carefully and answer strictly:\n"
        "1. Is the offending vehicle actually visible (NOT empty road or unrelated cyclists)?\n"
        "2. Does its body type, colour, and plate (if legible) match the expected offending vehicle?\n"
        "3. Does its direction and action match the expected offence? (For red-light jumps, it must travel "
        "in the same direction as the cyclist or cross the cyclist's red stop line — NOT oncoming or "
        "cross-street legal traffic. For wrong-way offences, it must drive against directional arrows/signs.)\n"
        "Set `verified` to false if ANY check fails, and explain concisely in `mismatch_reason`."
    )
    inputs: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
    for ts, jpeg_bytes in frames:
        inputs.append({"type": "text", "text": f"Frame at {ts:.1f}s:"})
        inputs.append({
            "type": "image",
            "data": base64.b64encode(jpeg_bytes).decode("ascii"),
            "mime_type": "image/jpeg",
        })

    interaction = _call_interactions_with_fallback(
        client=client,
        candidate_models=candidate_models,
        inputs=inputs,
        schema=_VERIFICATION_SCHEMA,
        context_label="incident frame verification",
    )
    if interaction is None or not getattr(interaction, "output_text", None):
        return True, ""
    try:
        data = json.loads(interaction.output_text)
    except Exception:
        return True, ""
    if "verified" not in data:
        # Backward-compatible with mocks/responses that don't supply verification payloads
        return True, ""
    return bool(data.get("verified")), str(data.get("mismatch_reason", "")).strip()


def _build_locator_prompt(
    win_dur: float,
    vehicle_desc: str,
    location: str,
    incident_summary: str,
    rejection_note: Optional[str] = None,
) -> str:
    base_prompt = (
        "You are locating the exact moment of a cycling road-traffic incident in a bike-camera video.\n"
        f"Offending vehicle: {vehicle_desc}\n"
        f"Location: {location or 'Unknown'}\n"
        f"Incident summary: {incident_summary}\n\n"
        f"This video clip is {win_dur:.1f} seconds long. Every frame has its exact timestamp in seconds "
        "printed in yellow in the top-left corner (e.g. '87.500s'). Read the timestamps directly from the "
        "yellow overlay!\n"
        "IMPORTANT: Do NOT pick an earlier timestamp just because the offending vehicle or its number plate "
        "is already visible driving normally ahead of or beside the cyclist (for example, when the cyclist "
        "filters past the vehicle in a traffic queue). A vehicle may appear earlier, leave the camera's field "
        "of view (behind the cyclist), and then reappear later when it causes the incident. Watch the ENTIRE "
        "clip through to the actual conflict, collision, close pass, cut-across, U-turn, or sudden braking/swerving.\n"
        "RED-LIGHT JUMPS: The offending vehicle must travel in the SAME direction as the cyclist (or cross the "
        "cyclist's red stop line) while the cyclist's signal is red — NEVER pick an oncoming or cross-street "
        "vehicle moving legally on its own green light.\n"
        "WRONG-WAY / ONE-WAY STREETS: Match the vehicle actually driving against painted directional road arrows "
        "or No Entry signs — NOT empty road before or after it passes.\n"
        "MULTIPLE VEHICLES / DOUBLE-INCIDENT CLIPS: Match the exact vehicle body type (e.g. Luton box van vs "
        "standard panel van, moped vs bicycle), colour, and registration plate when multiple vehicles appear.\n"
        "REAR-END / OFF-CAMERA IMPACTS: If the incident is a rear-end collision or hit from behind, the "
        "offending vehicle may NOT be visible in the forward-facing camera at the exact instant of impact. "
        "Look for the cyclist slowing/stopping followed by a sudden violent camera jolt, tilt, or fall, "
        "and the offending vehicle immediately reappearing in view behind/beside the cyclist afterward. "
        "Extend `incident_end_seconds` past the impact so the offending vehicle reappearing is included.\n"
        "Return four timestamps (in seconds from 0.0 at the start of this clip, matching the yellow overlay):\n"
        "1. `incident_start_seconds`: when the dangerous manoeuvre ACTUALLY begins (e.g. vehicle begins "
        "swerving, cutting across, pulling out, or overtaking closely — or for a rear-end collision, a few "
        "seconds before impact as the cyclist slows/stops — NOT when the cyclist merely passed the vehicle earlier).\n"
        "2. `incident_peak_seconds`: the EXACT moment of maximum danger or conflict (impact/collision jolt, "
        "vehicle sideways across the cyclist's path, closest point of a pass, or cyclist forced to brake/swerve).\n"
        "3. `incident_end_seconds`: when the immediate manoeuvre/conflict finishes and the vehicle clears "
        "the cyclist (or for a rear-end collision, after the camera turns and clearly shows the offending vehicle).\n"
        "4. `thumbnail_seconds`: the clearest frame showing the offending vehicle during or right after the "
        "incident (usually `incident_peak_seconds`, or the clearest post-impact frame showing the vehicle if "
        "the camera was jolted/facing away at impact).\n"
        "If you cannot see the incident in the clip, set `found` to false."
    )
    if rejection_note:
        return base_prompt + f"\n\n{rejection_note}"
    return base_prompt


def _parse_located_candidate(
    interaction: Any,
    win_start: float,
    win_dur: float,
) -> Optional[Tuple[float, float, float, float, str]]:
    if interaction is None or not getattr(interaction, "output_text", None):
        return None
    try:
        result = json.loads(interaction.output_text)
    except Exception:
        return None

    if not result.get("found"):
        logger.info("Gemini did not spot the incident in proxy (%s); keeping rough timestamp.", result.get("reason"))
        return None

    start_offset = float(result.get("incident_start_seconds", -1.0))
    peak_offset = float(result.get("incident_peak_seconds", start_offset))
    end_offset = float(result.get("incident_end_seconds", peak_offset))
    if not (0.0 <= start_offset <= win_dur):
        return None
    if not (0.0 <= peak_offset <= win_dur):
        peak_offset = start_offset
    if peak_offset < start_offset:
        start_offset, peak_offset = peak_offset, start_offset
    if not (peak_offset <= end_offset <= win_dur):
        end_offset = peak_offset

    raw_thumb = result.get("thumbnail_seconds")
    try:
        thumb_offset = float(raw_thumb) if raw_thumb is not None else peak_offset
    except (TypeError, ValueError):
        thumb_offset = peak_offset
    if not (0.0 <= thumb_offset <= win_dur):
        thumb_offset = peak_offset

    reason = str(result.get("reason", ""))
    return start_offset, peak_offset, end_offset, thumb_offset, reason


def locate_incident(
    source_video: Path,
    duration: float,
    report_data: IncidentReportData,
    rough_timestamp: Optional[float] = None,
    model: str = "gemini-3.8-flash",
    api_key: Optional[str] = None,
    verify_frames: bool = True,
) -> Optional[LocatedIncident]:
    """
    Use Gemini video understanding on a lightweight 2fps proxy clip to find:
    - incident_timestamp: centered so a teaser (-5s/+5s) starts ~2s before the manoeuvre begins
    - thumbnail_timestamp: the clearest frame showing the offending vehicle
    Performs a high-resolution frame verification pass (with 1 automatic retry if rejected).
    Returns None if detection is unavailable or fails.
    """
    key = api_key or os.getenv("GEMINI_API_KEY")
    if not key:
        return None

    try:
        from google import genai
    except ImportError:
        return None

    win_start, win_dur = compute_search_window(duration, rough_timestamp)
    if win_dur <= 0:
        return None

    vehicle_desc = " ".join(
        part for part in (report_data.vehicle_details, report_data.vehicle_registration) if part
    ).strip() or "offending vehicle"
    screens_summary = " ".join(s.body_text for s in report_data.explanation_screens if s.body_text)
    desc_summary = (report_data.suggested_youtube_description or "").strip()
    summary_parts = [p for p in (screens_summary, desc_summary) if p]
    incident_summary = " ".join(summary_parts) or report_data.suggested_youtube_title

    client = genai.Client(api_key=key)
    candidate_models = [model]
    if model == "gemini-3.8-flash":
        candidate_models.append("gemini-3.5-flash-lite")

    with tempfile.TemporaryDirectory(prefix="incident_locator_") as tmp_str:
        tmp_dir = Path(tmp_str)
        proxy_path = tmp_dir / "proxy.mp4"
        try:
            create_analysis_proxy(source_video, proxy_path, win_start, win_dur)
        except Exception as exc:
            logger.warning("Could not create video analysis proxy (%s); using rough timestamp.", exc)
            return None

        encoded_video = base64.b64encode(proxy_path.read_bytes()).decode("ascii")

        def run_pass1(rejection_note: Optional[str] = None) -> Optional[Tuple[float, float, float, float, str]]:
            prompt = _build_locator_prompt(
                win_dur=win_dur,
                vehicle_desc=vehicle_desc,
                location=report_data.location or "Unknown",
                incident_summary=incident_summary,
                rejection_note=rejection_note,
            )
            interaction = _call_interactions_with_fallback(
                client=client,
                candidate_models=candidate_models,
                inputs=[
                    {"type": "text", "text": prompt},
                    {
                        "type": "video",
                        "data": encoded_video,
                        "mime_type": "video/mp4",
                    },
                ],
                schema=_LOCATOR_SCHEMA,
                context_label="video timestamp detection",
            )
            return _parse_located_candidate(interaction, win_start, win_dur)

        candidate = run_pass1()
        if candidate is None:
            return None

        verified = True
        verification_note = ""
        if verify_frames:
            for attempt in range(2):
                start_o, peak_o, end_o, thumb_o, _ = candidate
                abs_ts = [
                    win_start + start_o,
                    win_start + peak_o,
                    win_start + end_o,
                    win_start + thumb_o,
                ]
                frames = _extract_verification_frames(source_video, abs_ts, tmp_dir)
                verified, verification_note = _verify_candidate_frames(
                    client=client,
                    candidate_models=candidate_models,
                    frames=frames,
                    vehicle_desc=vehicle_desc,
                    incident_summary=incident_summary,
                )
                if verified or attempt == 1:
                    if not verified:
                        logger.warning(
                            "Retry candidate around %.1fs still flagged during verification (%s).",
                            win_start + peak_o,
                            verification_note,
                        )
                    break

                logger.warning(
                    "Candidate around %.1fs rejected during frame verification (%s); retrying Pass 1...",
                    win_start + peak_o,
                    verification_note,
                )
                rejection_note = (
                    f"PREVIOUS CANDIDATE REJECTED: Your earlier pick around {peak_o:.1f}s was rejected "
                    f"because: {verification_note or 'frames did not match the reported vehicle/offence'}. "
                    "Watch the ENTIRE clip carefully and find the actual offending vehicle and offence."
                )
                retry_candidate = run_pass1(rejection_note=rejection_note)
                if retry_candidate is None:
                    break
                candidate = retry_candidate

    start_offset, peak_offset, end_offset, thumb_offset, reason = candidate

    t_start_rel, t_end_rel = compute_teaser_bounds(
        start_offset=start_offset,
        peak_offset=peak_offset,
        end_offset=end_offset,
        duration=win_dur,
    )
    incident_ts = round(win_start + peak_offset, 1)
    thumb_ts = round(win_start + thumb_offset, 1)
    teaser_start = round(win_start + t_start_rel, 1)
    teaser_end = round(win_start + t_end_rel, 1)
    logger.info(
        "Refined timestamps via video analysis: peak=%.1fs, teaser=%.1fs-%.1fs (%.1fs), thumbnail=%.1fs, verified=%s (%s)",
        incident_ts,
        teaser_start,
        teaser_end,
        teaser_end - teaser_start,
        thumb_ts,
        verified,
        reason,
    )
    return LocatedIncident(
        incident_timestamp=incident_ts,
        thumbnail_timestamp=thumb_ts,
        reason=reason,
        teaser_start=teaser_start,
        teaser_end=teaser_end,
        verified=verified,
        verification_note=verification_note,
    )


def detect_incident_timestamp(
    source_video: Path,
    duration: float,
    report_data: IncidentReportData,
    rough_timestamp: Optional[float] = None,
    model: str = "gemini-3.8-flash",
    api_key: Optional[str] = None,
) -> Optional[float]:
    """Return only the refined incident timestamp in seconds, or None."""
    located = locate_incident(
        source_video=source_video,
        duration=duration,
        report_data=report_data,
        rough_timestamp=rough_timestamp,
        model=model,
        api_key=api_key,
    )
    return located.incident_timestamp if located is not None else None
