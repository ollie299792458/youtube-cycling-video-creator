"""Parse police report PDFs locally (stripping PII) and send only sanitized incident text to Gemini."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import List, Optional

from .config import ChannelSettings
from .models import ExplanationScreen, IncidentReportData

logger = logging.getLogger(__name__)

# Sections that contain personal details and must NEVER be sent to the API
_SKIP_SECTION_HEADERS = {
    "your details",
    "your statement",
    "their details",
    "witnesses",
    "sign",
    "your court declaration",
    "signature box",
}

# Sections that resume safe incident/vehicle/evidence content
_KEEP_SECTION_HEADERS = {
    "your role in the incident",
    "other people involved",
    "their vehicle details",
    "incident details",
    "location",
    "conditions and visiblity",
    "conditions and visibility",
    "incident description",
    "road traffic offences",
    "evidence",
    "file 1",
    "file 2",
    "file 3",
}

# Boilerplate prefixes in Met Police Single Online Home PDFs (not needed by LLM)
_BOILERPLATE_PREFIXES = (
    "customer copy",
    "page ",
    "please note: digital media",
    "exhibit section:",
    "guidance: the court",
    "third party storage:",
    "third parties i.e.",
    "this form has been sent to",
    "by checking this box",
    "if you're unsure about the date",
    "if you already have a reference number",
)


def extract_raw_pdf_text(pdf_path: Path) -> str:
    """Extract plain text from a PDF locally using pypdf (with raw-byte fallback)."""
    try:
        import pypdf

        reader = pypdf.PdfReader(str(pdf_path))
        pages = [(page.extract_text() or "") for page in reader.pages]
        text = "\n".join(pages).strip()
        if text:
            return text
    except Exception:
        pass

    return pdf_path.read_bytes().decode("latin1", errors="ignore")


def sanitize_report_text(raw_text: str) -> str:
    """
    Strip all personal details (name, DOB, email, phone, home address/postcode,
    signature, witness details) and legal boilerplate locally before sending
    text to the Gemini API.
    """
    kept_lines: List[str] = []
    skipping = False
    stop_rest = False

    for line in raw_text.splitlines():
        stripped = line.strip()
        lower = stripped.lower()

        if not stripped:
            continue

        # Once we hit Witnesses or Sign at the end of the form, stop completely
        if lower in {"witnesses", "sign", "your court declaration", "signature box"}:
            stop_rest = True
            continue
        if stop_rest:
            continue

        if lower in _SKIP_SECTION_HEADERS:
            skipping = True
            continue

        if lower in _KEEP_SECTION_HEADERS or re.match(r"^person involved \d+$", lower):
            skipping = False
            kept_lines.append(stripped)
            continue

        if skipping:
            continue

        if any(lower.startswith(prefix) for prefix in _BOILERPLATE_PREFIXES):
            continue

        kept_lines.append(stripped)

    sanitized = "\n".join(kept_lines)

    # Defensive regex scrubbing in case any PII appears in non-standard report formats
    sanitized = re.sub(
        r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
        "[REDACTED_EMAIL]",
        sanitized,
    )
    sanitized = re.sub(
        r"(?:\+44\s?|0)7\d{3}\s?\d{6}\b",
        "[REDACTED_PHONE]",
        sanitized,
    )
    return sanitized.strip()


def extract_sanitized_report_text(pdf_path: Path) -> str:
    """Read a police report PDF locally and return only PII-stripped incident text."""
    raw_text = extract_raw_pdf_text(pdf_path)
    return sanitize_report_text(raw_text)


def _extract_pdf_incident_date(sanitized_text: str) -> Optional[str]:
    """
    Deterministically parse 'Date of the incident' (DD/MM/YYYY) and optional
    'Time of the incident' (HH:MM) from sanitized police report text so an LLM
    cannot hallucinate the wrong year.
    """
    lines = [ln.strip() for ln in sanitized_text.splitlines() if ln.strip()]
    iso_date: Optional[str] = None
    time_part: Optional[str] = None

    for idx, line in enumerate(lines):
        low = line.lower()
        if iso_date is None and low == "date of the incident" and idx + 1 < len(lines):
            m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", lines[idx + 1])
            if m:
                day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
                if 1 <= month <= 12 and 1 <= day <= 31:
                    iso_date = f"{year:04d}-{month:02d}-{day:02d}"
        elif time_part is None and low == "time of the incident" and idx + 1 < len(lines):
            m = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", lines[idx + 1])
            if m:
                hh, mm = int(m.group(1)), int(m.group(2))
                ss = int(m.group(3)) if m.group(3) else 0
                if 0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59:
                    time_part = f"{hh:02d}:{mm:02d}:{ss:02d}"

    if not iso_date:
        return None
    return f"{iso_date} {time_part}" if time_part else iso_date


def build_copywriting_rules(
    require_plate: bool = True,
    channel_settings: Optional[ChannelSettings] = None,
) -> str:
    """Shared channel copywriting & YouTube title/description rules for Gemini prompts."""
    cs = channel_settings or ChannelSettings()
    region_prefix = f"{cs.region} " if cs.region else ""
    plate_label = f"{region_prefix}vehicle registration / license plate".strip()
    plate_rule = (
        f"   - Include the vehicle's license plate naturally in one of the slides.\n"
        if require_plate
        else f"   - If a {plate_label} is clearly readable or spoken, include it naturally in one of the slides; NEVER invent or guess a plate.\n"
    )
    examples = cs.style_examples or [
        "AB12 CDE squeezed past with nowhere near enough clearance.",
        "Overtaking right before a junction puts cyclists in real danger.",
    ]
    examples_block = "\n".join(f'   - "{ex}"' for ex in examples)
    extra_block = (
        f"   - Additional channel guidance: {cs.extra_instructions}\n"
        if cs.extra_instructions
        else ""
    )
    return (
        f"Draft 1 or 2 ultra-snappy full-screen text slides (each shown for ~4 seconds) in a {cs.tone}.\n"
        "   Style examples for this channel:\n"
        f"{examples_block}\n"
        "   STRICT RULES for the slides:\n"
        "   - Be directly critical of the driver's (or road user's) dangerous, selfish, or careless behaviour — never soften or hedge it with passive phrasing like 'leaves little room for error' or 'zero room for error'.\n"
        "   - Criticize ONLY this specific driver's (or rider's) actions — NEVER generalize, stereotype, or blame a whole category of road users (e.g. do NOT write 'white van drivers', 'taxi drivers', 'BMW drivers', 'moped riders', or 'all drivers' — write 'this driver' or refer to the specific plate instead).\n"
        "   - Call out the real-world danger clearly (e.g. forcing the cyclist to brake hard to avoid a collision, risking someone's safety to save two seconds, cutting across a cyclist right after overtaking, squeezing past well under 1.5m).\n"
        "   - Keep each slide super short: 1 punchy sentence (~10-18 words, max ~105 characters) so it reads effortlessly on screen.\n"
        "   - Split across 2 slides when helpful (e.g., Slide 1: sharp call-out or rhetorical question about the manoeuvre; Slide 2: license plate (if known) + direct road-safety call-out).\n"
        + plate_rule
        + f"   - Imply {cs.traffic_rules} naturally without sounding like a dry textbook.\n"
        "   - Do NOT include any other identifiers on the slides: NO police report reference number, NO date/time, NO street address or postcode, and NO personal names.\n"
        "   - Do NOT invent or state a police outcome (no fines, points, or courses — the outcome is unknown).\n"
        + extra_block
        + "   - Leave 'heading' empty (\"\") and put the slide copy in 'body_text'.\n"
        "For YouTube metadata:\n"
        "   - An engaging, factual YouTube title (can include the license plate if known, with NO month, year, or date in the title).\n"
        "   - A short YouTube description that includes the month and year of the incident if known "
        "(e.g. 'Recorded in October 2021.') with no personal names, postcodes, or police report reference numbers.\n"
        "   - Name ONLY the specific offence/event that actually occurred (e.g. right hook, left hook, close pass, red light jump, phone use, careless pull-out) — NEVER stack or combine unrelated offence labels like 'Right Hook Close Pass' when only one happened.\n"
    )


def parse_police_report(
    pdf_path: Path,
    model: str = "gemini-3.8-flash",
    api_key: Optional[str] = None,
    allow_fallback: bool = False,
    user_feedback: Optional[str] = None,
    channel_settings: Optional[ChannelSettings] = None,
) -> IncidentReportData:
    """
    Extract and sanitize incident text locally from a police report PDF,
    then send only the sanitized text (never the raw PDF or personal details)
    to the Gemini Interactions API.
    """
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF report not found: {pdf_path}")

    sanitized_text = extract_sanitized_report_text(pdf_path)

    # Check for Gemini SDK
    try:
        from google import genai
    except ImportError as exc:
        if allow_fallback:
            logger.warning(
                "google-genai package not found; using offline heuristic fallback parser."
            )
            return _fallback_heuristic_parser(pdf_path, sanitized_text)
        raise RuntimeError(
            "The 'google-genai' package is required to parse PDF reports with Gemini. "
            "Install dependencies with: pip install -r requirements.txt "
            "(or pass --offline-fallback for offline regex parsing)."
        ) from exc

    key = api_key or os.getenv("GEMINI_API_KEY")
    if not key:
        if allow_fallback:
            logger.warning(
                "GEMINI_API_KEY not set; using offline heuristic fallback parser."
            )
            return _fallback_heuristic_parser(pdf_path, sanitized_text)
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Add GEMINI_API_KEY to your .env file or environment "
            "(or pass --offline-fallback for offline regex parsing)."
        )

    client = genai.Client(api_key=key)

    cs = channel_settings or ChannelSettings()
    channel_desc = f"a {cs.region} cycling YouTube channel" if cs.region else "a cycling YouTube channel"
    prompt = (
        f"You are writing short, punchy on-screen text slides for {channel_desc} "
        "based on a sanitized excerpt of a police incident report.\n\n"
        "Extract:\n"
        "1. The report reference number (use filename stem if omitted), incident date/time, road location, "
        "offending vehicle registration plate, and vehicle make/model/colour.\n"
        "2. Exact video filename(s) referenced or submitted with this report (e.g. 20250615_0830_close_pass_AB12 CDE.mp4, DJI_0012.MP4). "
        "Strip any leading police exhibit prefix such as 'EX/1 ' or 'EX/2 ', and preserve spaces inside the actual filename.\n"
        "3. The timestamp in seconds within the clip where the incident occurs, if stated (e.g. '01:45' -> 105.0, or '1 min before and after' -> 60.0).\n"
        "4. " + build_copywriting_rules(require_plate=True, channel_settings=cs)
    )
    if user_feedback:
        prompt += f"\nUSER REVISION FEEDBACK (apply this to the slides/title):\n{user_feedback.strip()}\n"

    prompt += f"\n--- SANITIZED INCIDENT REPORT EXCERPT ---\n{sanitized_text}\n--- END EXCERPT ---"

    schema = IncidentReportData.model_json_schema()

    candidate_models = [model]
    if model == "gemini-3.8-flash":
        candidate_models.append("gemini-3.5-flash-lite")

    interaction = None
    last_error: Optional[Exception] = None
    for idx, candidate_model in enumerate(candidate_models):
        try:
            interaction = client.interactions.create(
                model=candidate_model,
                input=prompt,
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": schema,
                },
            )
            break
        except Exception as exc:
            last_error = exc
            is_transient = "503" in str(exc) or "service_unavailable" in str(exc).lower() or "high demand" in str(exc).lower()
            if is_transient and idx + 1 < len(candidate_models):
                logger.warning(
                    "Model %s returned 503 (high demand); falling back to %s...",
                    candidate_model,
                    candidate_models[idx + 1],
                )
                continue
            raise

    if interaction is None:
        raise last_error or RuntimeError("Gemini interaction failed.")

    output_text = interaction.output_text
    if not output_text:
        raise ValueError("Gemini returned empty output.")

    parsed = IncidentReportData.model_validate_json(output_text)
    if not parsed.report_reference:
        parsed.report_reference = pdf_path.stem
    pdf_date = _extract_pdf_incident_date(sanitized_text)
    if pdf_date:
        parsed.incident_date = pdf_date
    return parsed


def _fallback_heuristic_parser(pdf_path: Path, sanitized_text: Optional[str] = None) -> IncidentReportData:
    """
    Fallback parser when --offline-fallback is explicitly enabled without Gemini.
    Extracts video filenames and UK registration plates using regex heuristics.
    """
    raw_text = sanitized_text if sanitized_text is not None else extract_raw_pdf_text(pdf_path)
    ref = pdf_path.stem

    # Detect common video patterns (including spaces in filenames like '20250615_close_pass_AB12 CDE.mp4')
    video_matches = re.findall(
        r"[A-Za-z0-9_\-]+(?:[ ][A-Za-z0-9_\-]+)*\.(?:mp4|mov|mkv|avi)",
        raw_text,
        re.IGNORECASE,
    )

    # Detect registration patterns (UK style)
    reg_matches = re.findall(r"\b[A-Z]{2}[0-9]{2}\s?[A-Z]{3}\b", raw_text)
    reg = reg_matches[0] if reg_matches else None

    plate_label = reg or "This driver"
    screens = [
        ExplanationScreen(
            heading="",
            body_text=f"{plate_label} didn't leave enough space when passing.",
        ),
        ExplanationScreen(
            heading="",
            body_text="You need to leave at least 1.5 metres when overtaking a cyclist.",
        ),
    ]

    return IncidentReportData(
        report_reference=ref,
        incident_date=None,
        location=None,
        vehicle_registration=reg,
        vehicle_details=None,
        video_filenames=video_matches,
        incident_timestamp_seconds=None,
        explanation_screens=screens,
        suggested_youtube_title=f"Close Pass - {plate_label}",
        suggested_youtube_description="Cycling incident footage.",
    )
