"""Multimodal Gemini video analysis to infer why an unreported clip was saved."""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import AppConfig, ChannelSettings
from .models import CandidateTimestamp, ExplanationScreen, IncidentReportData, VideoInferenceMeta
from .report_parser import build_copywriting_rules
from .video_editor import VideoProperties

logger = logging.getLogger(__name__)

_FILENAME_DT_RE = re.compile(r"(\d{8})(?:_(\d{4,6}))?")
_INLINE_VIDEO_MAX_BYTES = 15 * 1024 * 1024  # 15 MB inline threshold; larger uses Files API

INCIDENT_CATEGORIES = [
    "close_pass",
    "left_hook",
    "right_hook",
    "red_light_jump",
    "phone_use",
    "pull_out",
    "blocking_bike_lane",
    "tailgating",
    "dooring_risk",
    "pedestrian_or_cyclist_hazard",
    "abuse_or_confrontation",
    "other_notable",
    "unclear",
]

_MOTOR_VEHICLE_CATEGORIES = {
    "close_pass",
    "left_hook",
    "right_hook",
    "red_light_jump",
    "phone_use",
    "pull_out",
    "blocking_bike_lane",
    "tailgating",
    "dooring_risk",
}

_PASS1_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "found": {
            "type": "boolean",
            "description": "True if a clear incident or notable event explaining why the clip was saved is visible or audible.",
        },
        "incident_category": {
            "type": "string",
            "enum": INCIDENT_CATEGORIES,
            "description": "Primary category of the incident or event.",
        },
        "inferred_summary": {
            "type": "string",
            "description": "1-2 sentence plain-English summary of why the cyclist likely saved this clip.",
        },
        "incident_start_seconds": {
            "type": "number",
            "description": "Timestamp in seconds (matching the yellow top-left overlay) when the key manoeuvre/event begins.",
        },
        "incident_peak_seconds": {
            "type": "number",
            "description": "Timestamp in seconds (matching the yellow top-left overlay) with the clearest view of the event/vehicle.",
        },
        "candidate_timestamps": {
            "type": "array",
            "description": "Up to 3 candidate moments if multiple or ambiguous events occur in the clip.",
            "items": {
                "type": "object",
                "properties": {
                    "start_seconds": {"type": "number"},
                    "peak_seconds": {"type": "number"},
                    "description": {"type": "string"},
                },
                "required": ["start_seconds", "peak_seconds", "description"],
            },
        },
        "vehicle_registration": {
            "type": ["string", "null"],
            "description": "UK vehicle registration plate ONLY if clearly legible or clearly spoken aloud; null otherwise.",
        },
        "vehicle_details": {
            "type": ["string", "null"],
            "description": "Colour, make/type of offending vehicle if applicable (e.g. 'Black hatchback', 'White transit van').",
        },
        "location": {
            "type": ["string", "null"],
            "description": "Road or junction name ONLY if clearly visible on signage; null otherwise.",
        },
        "confidence_score": {
            "type": "number",
            "description": "Confidence from 0.0 (no idea) to 1.0 (completely certain what happened, when, and who).",
        },
        "confidence_level": {
            "type": "string",
            "enum": ["high", "medium", "low"],
            "description": "Overall confidence tier.",
        },
        "uncertainty_reasons": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Specific reasons for uncertainty (e.g. 'plate unreadable', 'two separate passes', 'no clear offence').",
        },
        "explanation_screens": {
            "type": "array",
            "description": "1 or 2 proposed full-screen text slides.",
            "items": {
                "type": "object",
                "properties": {
                    "heading": {"type": "string"},
                    "body_text": {"type": "string"},
                },
                "required": ["heading", "body_text"],
            },
        },
        "suggested_youtube_title": {"type": "string"},
        "suggested_youtube_description": {"type": "string"},
    },
    "required": [
        "found",
        "incident_category",
        "inferred_summary",
        "incident_start_seconds",
        "incident_peak_seconds",
        "confidence_score",
        "confidence_level",
        "uncertainty_reasons",
        "explanation_screens",
        "suggested_youtube_title",
        "suggested_youtube_description",
    ],
}

_PASS2_PLATE_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "plate_readable": {"type": "boolean"},
        "vehicle_registration": {"type": ["string", "null"]},
        "vehicle_details": {"type": ["string", "null"]},
        "confidence": {"type": "number"},
        "notes": {"type": "string"},
    },
    "required": ["plate_readable", "confidence", "notes"],
}

_NOTES_COPY_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "vehicle_registration": {"type": ["string", "null"]},
        "vehicle_details": {"type": ["string", "null"]},
        "explanation_screens": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "heading": {"type": "string"},
                    "body_text": {"type": "string"},
                },
                "required": ["heading", "body_text"],
            },
        },
        "suggested_youtube_title": {"type": "string"},
        "suggested_youtube_description": {"type": "string"},
    },
    "required": [
        "explanation_screens",
        "suggested_youtube_title",
        "suggested_youtube_description",
    ],
}


def extract_video_incident_date(video_path: Path) -> Optional[str]:
    """
    Extract incident date/time from filename (YYYYMMDD[_HHMM]), ffprobe creation_time,
    or file mtime fallback, formatted as 'YYYY-MM-DD HH:MM'.
    """
    match = _FILENAME_DT_RE.search(video_path.stem)
    if match:
        date_part = match.group(1)
        time_part = (match.group(2) or "0000").ljust(6, "0")[:6]
        try:
            dt = datetime.strptime(f"{date_part}{time_part}", "%Y%m%d%H%M%S")
            return dt.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            pass

    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "quiet", "-print_format", "json",
                "-show_entries", "format_tags=creation_time",
                str(video_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout)
            raw_ct = ((data.get("format") or {}).get("tags") or {}).get("creation_time")
            if isinstance(raw_ct, str) and raw_ct.strip():
                iso = raw_ct.strip()
                if iso.endswith("Z"):
                    iso = iso[:-1] + "+00:00"
                dt = datetime.fromisoformat(iso)
                if dt.tzinfo is not None:
                    dt = dt.astimezone(timezone.utc)
                return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        pass

    try:
        mtime = video_path.stat().st_mtime
        return datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return None


def create_inference_proxy(
    source_video: Path,
    output_path: Path,
    props: VideoProperties,
    fps: int = 2,
    include_audio: bool = True,
) -> Path:
    """
    Create a lightweight 480p proxy of the full clip with burned-in timestamps and
    optional low-bitrate mono audio for Gemini intent inference.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    safe_fps = max(1, int(fps))
    vf = (
        f"scale=480:-2,fps={safe_fps},"
        "drawtext=text='%{pts\\:flt}s':x=8:y=8:fontsize=22:fontcolor=yellow:"
        "box=1:boxcolor=black@0.75:boxborderw=4"
    )
    cmd = ["ffmpeg", "-y", "-i", str(source_video)]
    if include_audio and props.has_audio:
        cmd.extend(["-ac", "1", "-c:a", "aac", "-b:a", "32k"])
    else:
        cmd.append("-an")
    cmd.extend([
        "-vf", vf,
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "30",
        "-pix_fmt", "yuv420p",
        str(output_path),
    ])
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if res.returncode != 0 or not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError(f"FFmpeg inference proxy creation failed ({res.returncode}): {res.stderr}")
    return output_path


def extract_verification_frames(
    source_video: Path,
    output_dir: Path,
    timestamps: List[float],
    max_width: int = 1920,
) -> List[Path]:
    """Extract high-resolution JPEG frames around candidate timestamps for plate/detail verification."""
    output_dir.mkdir(parents=True, exist_ok=True)
    frames: List[Path] = []
    for idx, ts in enumerate(timestamps, start=1):
        out_path = output_dir / f"frame_{idx}.jpg"
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{max(0.0, ts):.3f}",
            "-i", str(source_video),
            "-frames:v", "1",
            "-vf", f"scale='min({max_width},iw)':-2",
            "-q:v", "2",
            str(out_path),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0:
            frames.append(out_path)
    return frames


def _run_gemini_interaction(
    client: Any,
    model: str,
    input_items: Any,
    schema: Dict[str, Any],
) -> tuple[str, str]:
    """Call client.interactions.create with 503 fallback to gemini-3.5-flash-lite."""
    candidate_models = [model]
    if model == "gemini-3.8-flash":
        candidate_models.append("gemini-3.5-flash-lite")

    last_error: Optional[Exception] = None
    for idx, candidate_model in enumerate(candidate_models):
        try:
            interaction = client.interactions.create(
                model=candidate_model,
                input=input_items,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": schema,
                },
            )
            if not interaction or not interaction.output_text:
                raise ValueError(f"Gemini ({candidate_model}) returned empty output.")
            return interaction.output_text, candidate_model
        except Exception as exc:
            last_error = exc
            is_transient = (
                "503" in str(exc)
                or "service_unavailable" in str(exc).lower()
                or "high demand" in str(exc).lower()
            )
            if is_transient and idx + 1 < len(candidate_models):
                logger.warning(
                    "Model %s returned 503; falling back to %s...",
                    candidate_model,
                    candidate_models[idx + 1],
                )
                continue
            raise

    raise last_error or RuntimeError("Gemini interaction failed.")


def _normalize_plate(raw_plate: Optional[str]) -> Optional[str]:
    if not raw_plate:
        return None
    cleaned = " ".join(str(raw_plate).upper().split())
    if cleaned in {"", "UNKNOWN", "N/A", "NA", "NONE", "NULL", "UNREADABLE"}:
        return None
    return cleaned


def determine_review_status(
    found: bool,
    incident_category: str,
    confidence_score: float,
    confidence_level: str,
    vehicle_registration: Optional[str],
    candidate_count: int,
    uncertainty_reasons: List[str],
    confidence_threshold: float = 0.80,
    require_review_if_no_plate: bool = True,
    always_review: bool = False,
) -> tuple[str, List[str]]:
    """
    Decide whether an inferred clip can auto-render ('auto_approved') or must be
    reviewed in the web app ('needs_review'). Returns (review_status, merged_reasons).
    """
    reasons = list(dict.fromkeys(r.strip() for r in uncertainty_reasons if r and r.strip()))

    if always_review:
        if "always_review_unreported enabled" not in reasons:
            reasons.append("always_review_unreported enabled")
    if not found:
        if "no clear incident detected" not in reasons:
            reasons.append("no clear incident detected")
    if incident_category == "unclear":
        if "incident category unclear" not in reasons:
            reasons.append("incident category unclear")
    if confidence_score < confidence_threshold:
        msg = f"confidence {confidence_score:.2f} < threshold {confidence_threshold:.2f}"
        if msg not in reasons:
            reasons.append(msg)
    if confidence_level != "high":
        msg = f"confidence level is {confidence_level}"
        if msg not in reasons:
            reasons.append(msg)
    if candidate_count > 1:
        msg = f"{candidate_count} candidate moments detected"
        if msg not in reasons:
            reasons.append(msg)
    if (
        require_review_if_no_plate
        and incident_category in _MOTOR_VEHICLE_CATEGORIES
        and not _normalize_plate(vehicle_registration)
    ):
        msg = "vehicle registration plate not confirmed"
        if msg not in reasons:
            reasons.append(msg)

    needs_review = (
        always_review
        or not found
        or incident_category == "unclear"
        or confidence_score < confidence_threshold
        or confidence_level != "high"
        or candidate_count > 1
        or (
            require_review_if_no_plate
            and incident_category in _MOTOR_VEHICLE_CATEGORIES
            and not _normalize_plate(vehicle_registration)
        )
    )
    return ("needs_review" if needs_review else "auto_approved"), reasons


def _anchor_timestamps(
    start_offset: float,
    peak_offset: float,
    duration: float,
) -> tuple[float, float]:
    """Anchor teaser center ~2-3s after incident start so -5s/+5s captures the lead-up."""
    safe_dur = max(0.1, duration)
    s = max(0.0, min(safe_dur, start_offset))
    p = max(0.0, min(safe_dur, peak_offset))
    if p < s:
        s, p = p, s
    teaser_center = min(safe_dur, max(s, min((s + p) / 2.0, s + 3.0)))
    return round(teaser_center, 1), round(p, 1)


def _offline_fallback_video_analysis(
    source_video: Path,
    clip_id: str,
    duration: float,
) -> Tuple[IncidentReportData, float, Optional[float]]:
    incident_date = extract_video_incident_date(source_video)
    mid = round(max(0.0, duration / 2.0), 1)
    screens = [
        ExplanationScreen(
            heading="",
            body_text="Needs review: describe why this cycling clip was saved.",
        )
    ]
    inf = VideoInferenceMeta(
        confidence_score=0.0,
        confidence_level="low",
        incident_category="unclear",
        inferred_summary="Offline fallback: Gemini analysis was skipped.",
        uncertainty_reasons=["offline fallback mode"],
        candidate_timestamps=[],
        analysis_model="offline_fallback",
    )
    report = IncidentReportData(
        report_reference=clip_id,
        incident_date=incident_date,
        location=None,
        vehicle_registration=None,
        vehicle_details=None,
        video_filenames=[source_video.name],
        incident_timestamp_seconds=mid,
        explanation_screens=screens,
        suggested_youtube_title=f"Cycling Clip ({source_video.stem})",
        suggested_youtube_description="Cycling camera footage (pending review).",
        source_type="inferred_video",
        review_status="needs_review",
        inference=inf,
    )
    return report, mid, mid


def read_plate_at_timestamp(
    source_video: Path,
    timestamp: float,
    duration: float,
    model: str = "gemini-3.8-flash",
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Extract high-res frames around `timestamp` and ask Gemini to read the number plate."""
    key = api_key or os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set.")
    from google import genai

    t = max(0.0, min(duration if duration > 0 else timestamp, timestamp))
    sample_times = sorted({
        round(max(0.0, t - 0.5), 2),
        round(t, 2),
        round(min(duration, t + 0.5) if duration > 0 else t + 0.5, 2),
    })

    with tempfile.TemporaryDirectory(prefix="plate_check_") as tmp_dir_str:
        frames = extract_verification_frames(source_video, Path(tmp_dir_str), sample_times)
        if not frames:
            return {"plate_readable": False, "vehicle_registration": None, "vehicle_details": None, "confidence": 0.0, "notes": "Could not extract frames."}

        inputs: List[Dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    "Inspect these full-resolution bike-camera frames around the incident moment. "
                    "Read the offending vehicle's registration / license plate ONLY if every character is clearly legible. "
                    "Never guess blurry characters. Also note vehicle colour/make/model."
                ),
            }
        ]
        for fp in frames:
            inputs.append({
                "type": "image",
                "data": base64.b64encode(fp.read_bytes()).decode("ascii"),
                "mime_type": "image/jpeg",
            })

        client = genai.Client(api_key=key)
        output_text, _ = _run_gemini_interaction(client, model, inputs, _PASS2_PLATE_SCHEMA)
        result = json.loads(output_text)
        result["vehicle_registration"] = _normalize_plate(result.get("vehicle_registration"))
        return result


def generate_copy_from_notes(
    user_notes: str,
    source_video: Optional[Path] = None,
    incident_date: Optional[str] = None,
    vehicle_registration: Optional[str] = None,
    incident_timestamp: Optional[float] = None,
    duration: float = 0.0,
    model: str = "gemini-3.8-flash",
    api_key: Optional[str] = None,
    inspect_frames: bool = False,
    channel_settings: Optional[ChannelSettings] = None,
) -> Dict[str, Any]:
    """
    Generate channel-style 1-2 explanation slides, YouTube title, and description
    from short human-entered notes (optionally inspecting frames around incident_timestamp).
    """
    key = api_key or os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set.")
    from google import genai

    cs = channel_settings or ChannelSettings()
    channel_desc = f"a {cs.region} cycling YouTube channel" if cs.region else "a cycling YouTube channel"
    norm_plate = _normalize_plate(vehicle_registration)
    prompt = (
        f"You are writing short, punchy on-screen text slides and YouTube metadata for {channel_desc} "
        "based on the cyclist's notes about an incident clip.\n\n"
        f"Cyclist notes: {user_notes.strip()}\n"
        f"Known vehicle registration: {norm_plate or 'Not provided'}\n"
        f"Incident date: {incident_date or 'Unknown'}\n\n"
        + build_copywriting_rules(require_plate=bool(norm_plate), channel_settings=cs)
    )

    inputs: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
    with tempfile.TemporaryDirectory(prefix="notes_frames_") as tmp_dir_str:
        if inspect_frames and source_video is not None and source_video.is_file() and incident_timestamp is not None:
            t = max(0.0, incident_timestamp)
            ts_list = sorted({
                round(max(0.0, t - 0.5), 2),
                round(t, 2),
                round(min(duration, t + 0.5) if duration > 0 else t + 0.5, 2),
            })
            for fp in extract_verification_frames(source_video, Path(tmp_dir_str), ts_list):
                inputs.append({
                    "type": "image",
                    "data": base64.b64encode(fp.read_bytes()).decode("ascii"),
                    "mime_type": "image/jpeg",
                })

        client = genai.Client(api_key=key)
        output_text, used_model = _run_gemini_interaction(client, model, inputs, _NOTES_COPY_SCHEMA)
        parsed = json.loads(output_text)
        if not parsed.get("vehicle_registration") and norm_plate:
            parsed["vehicle_registration"] = norm_plate
        else:
            parsed["vehicle_registration"] = _normalize_plate(parsed.get("vehicle_registration"))
        parsed["analysis_model"] = used_model
        return parsed


def analyze_unreported_video(
    source_video: Path,
    clip_id: str,
    props: VideoProperties,
    cfg: AppConfig,
    allow_fallback: bool = False,
) -> Tuple[IncidentReportData, float, Optional[float]]:
    """
    Analyze an unreported 2-4 minute cycling clip with Gemini to infer why it was saved,
    propose explanation slides + YouTube title/description, and decide whether it can
    auto-render ('auto_approved') or needs human review ('needs_review').
    """
    key = cfg.gemini_api_key or os.getenv("GEMINI_API_KEY")
    if not key:
        if allow_fallback:
            logger.warning("GEMINI_API_KEY not set; using offline fallback for %s.", clip_id)
            return _offline_fallback_video_analysis(source_video, clip_id, props.duration)
        raise RuntimeError("GEMINI_API_KEY is not set (or pass --offline-fallback).")

    try:
        from google import genai
    except ImportError as exc:
        if allow_fallback:
            return _offline_fallback_video_analysis(source_video, clip_id, props.duration)
        raise RuntimeError("google-genai package is required for video analysis.") from exc

    incident_date = extract_video_incident_date(source_video)
    client = genai.Client(api_key=key)

    region_prefix = f"{cfg.channel.region} " if cfg.channel.region else ""
    plate_desc = f"{region_prefix}registration / license plate".strip()
    prompt = (
        f"You are analysing a {region_prefix}bike-camera clip (typically 2-4 minutes) that has NO police report attached.\n"
        "Your job is to figure out WHY the cyclist saved this clip, pinpoint when the key event happens, "
        "assess your confidence honestly, and propose draft YouTube slides, title, and description.\n\n"
        f"Filename hint (may be generic like DJI_0012 or descriptive — verify against actual video/audio): {source_video.stem}\n"
        f"Clip duration: {props.duration:.1f}s | Extracted date: {incident_date or 'Unknown'}\n\n"
        "Instructions:\n"
        "1. Every frame has its exact timestamp in seconds printed in yellow in the top-left corner (e.g. '87.500s'). "
        "Listen to audio too if present (e.g. cyclist reading out a number plate, horn, shouting, braking).\n"
        "2. Identify the primary incident/event (`incident_category`, `inferred_summary`, `incident_start_seconds`, `incident_peak_seconds`). "
        "If multiple moments could be the reason, list up to 3 in `candidate_timestamps` and mark lower confidence.\n"
        f"3. Only report `vehicle_registration` if clearly legible or clearly spoken aloud; otherwise set it to null.\n"
        "4. Score `confidence_score` (0.0-1.0) and `confidence_level` ('high', 'medium', 'low') conservatively. "
        "List any gaps in `uncertainty_reasons` (e.g. 'plate unreadable', 'unclear why clip was saved', 'multiple candidate moments').\n"
        "5. ALWAYS propose a best-effort draft for `explanation_screens`, `suggested_youtube_title`, and `suggested_youtube_description`, "
        "even when confidence is low:\n"
        + build_copywriting_rules(require_plate=False, channel_settings=cfg.channel)
    )

    uploaded_file = None
    with tempfile.TemporaryDirectory(prefix="video_analyzer_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        proxy_path = tmp_dir / "proxy.mp4"
        create_inference_proxy(
            source_video=source_video,
            output_path=proxy_path,
            props=props,
            fps=cfg.inference.proxy_fps,
            include_audio=cfg.inference.include_audio,
        )

        try:
            if proxy_path.stat().st_size <= _INLINE_VIDEO_MAX_BYTES:
                video_part: Dict[str, Any] = {
                    "type": "video",
                    "data": base64.b64encode(proxy_path.read_bytes()).decode("ascii"),
                    "mime_type": "video/mp4",
                }
            else:
                uploaded_file = client.files.upload(file=str(proxy_path))
                video_part = {
                    "type": "video",
                    "uri": uploaded_file.uri,
                    "mime_type": "video/mp4",
                }

            output_text, used_model = _run_gemini_interaction(
                client=client,
                model=cfg.gemini_model,
                input_items=[{"type": "text", "text": prompt}, video_part],
                schema=_PASS1_SCHEMA,
            )
        finally:
            if uploaded_file is not None:
                try:
                    client.files.delete(name=uploaded_file.name)
                except Exception:
                    pass

        result = json.loads(output_text)

        found = bool(result.get("found", False))
        category = str(result.get("incident_category") or "unclear")
        conf_score = max(0.0, min(1.0, float(result.get("confidence_score", 0.0))))
        conf_level = str(result.get("confidence_level") or "low").lower()
        if conf_level not in {"high", "medium", "low"}:
            conf_level = "low"
        plate = _normalize_plate(result.get("vehicle_registration"))
        vehicle_details = result.get("vehicle_details")
        uncertainty_reasons: List[str] = list(result.get("uncertainty_reasons") or [])

        start_s = float(result.get("incident_start_seconds", props.duration / 2.0))
        peak_s = float(result.get("incident_peak_seconds", start_s))
        incident_ts, thumb_ts = _anchor_timestamps(start_s, peak_s, props.duration)

        # Conditional Pass 2: inspect full-res frames around peak to verify plate
        plate_verified = False
        plate_uncertain = any("plate" in r.lower() or "reg" in r.lower() for r in uncertainty_reasons)
        if (
            cfg.inference.high_res_plate_pass
            and found
            and category in _MOTOR_VEHICLE_CATEGORIES
            and (not plate or plate_uncertain or conf_score < cfg.inference.confidence_threshold)
        ):
            sample_times = sorted({
                round(max(0.0, thumb_ts + delta), 2)
                for delta in (-1.0, -0.5, 0.0, 0.5, 1.0)
                if 0.0 <= max(0.0, thumb_ts + delta) <= max(0.1, props.duration)
            })
            frames = extract_verification_frames(source_video, tmp_dir / "frames", sample_times)
            if frames:
                pass2_inputs: List[Dict[str, Any]] = [
                    {
                        "type": "text",
                        "text": (
                            f"Pass 1 inferred: {result.get('inferred_summary', '')}. "
                            "Inspect these full-resolution frames around the peak moment. "
                            "Read the offending vehicle's registration / license plate ONLY if every character is clearly legible."
                        ),
                    }
                ]
                for fp in frames:
                    pass2_inputs.append({
                        "type": "image",
                        "data": base64.b64encode(fp.read_bytes()).decode("ascii"),
                        "mime_type": "image/jpeg",
                    })
                try:
                    p2_text, _ = _run_gemini_interaction(client, used_model, pass2_inputs, _PASS2_PLATE_SCHEMA)
                    p2 = json.loads(p2_text)
                    p2_plate = _normalize_plate(p2.get("vehicle_registration"))
                    if p2.get("plate_readable") and p2_plate:
                        plate = p2_plate
                        plate_verified = True
                        if p2.get("vehicle_details"):
                            vehicle_details = p2["vehicle_details"]
                        uncertainty_reasons = [
                            r for r in uncertainty_reasons
                            if "plate" not in r.lower() and "reg" not in r.lower()
                        ]
                except Exception as exc:
                    logger.warning("Pass 2 high-res plate check failed for %s: %s", clip_id, exc)

    candidates = [
        CandidateTimestamp.model_validate(c)
        for c in (result.get("candidate_timestamps") or [])
        if isinstance(c, dict)
    ]

    review_status, merged_reasons = determine_review_status(
        found=found,
        incident_category=category,
        confidence_score=conf_score,
        confidence_level=conf_level,
        vehicle_registration=plate,
        candidate_count=len(candidates),
        uncertainty_reasons=uncertainty_reasons,
        confidence_threshold=cfg.inference.confidence_threshold,
        require_review_if_no_plate=cfg.inference.require_review_if_no_plate,
        always_review=cfg.inference.always_review_unreported,
    )

    screens = [
        ExplanationScreen.model_validate(s)
        for s in (result.get("explanation_screens") or [])
        if isinstance(s, dict) and s.get("body_text")
    ]
    if not screens:
        screens = [
            ExplanationScreen(
                heading="",
                body_text=result.get("inferred_summary") or "Needs review: describe this cycling incident.",
            )
        ]

    inf_meta = VideoInferenceMeta(
        confidence_score=round(conf_score, 3),
        confidence_level=conf_level,
        incident_category=category,
        inferred_summary=str(result.get("inferred_summary") or ""),
        uncertainty_reasons=merged_reasons,
        candidate_timestamps=candidates,
        plate_verified_high_res=plate_verified,
        analysis_model=used_model,
    )

    report_data = IncidentReportData(
        report_reference=clip_id,
        incident_date=incident_date,
        location=result.get("location"),
        vehicle_registration=plate,
        vehicle_details=vehicle_details,
        video_filenames=[source_video.name],
        incident_timestamp_seconds=incident_ts,
        explanation_screens=screens,
        suggested_youtube_title=str(result.get("suggested_youtube_title") or f"Cycling Clip ({source_video.stem})"),
        suggested_youtube_description=str(result.get("suggested_youtube_description") or ""),
        source_type="inferred_video",
        review_status=review_status,
        inference=inf_meta,
    )
    return report_data, incident_ts, thumb_ts
