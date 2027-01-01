"""CLI entry point for YouTube Cycling Video Creator."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import List, Optional

from .card_renderer import render_explanation_cards, render_short_backdrop
from .config import AppConfig, load_config
from .incident_locator import locate_incident
from .models import ExplanationScreen, IncidentReportData, VideoInferenceMeta
from .report_finder import find_report_pdf
from .report_parser import extract_sanitized_report_text, parse_police_report
from .review_state import atomic_write_json, upsert_review_record
from .video_analyzer import analyze_unreported_video, extract_video_incident_date, generate_copy_from_notes
from .video_editor import (
    VideoProperties,
    assemble_short_video,
    assemble_video,
    compute_full_clip_bounds,
    create_card_clip,
    create_slow_mo_clip,
    create_teaser_clip,
    probe_video,
)
from .video_finder import derive_clip_id, find_all_matching_videos, find_video_file

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("cycling_video")


def parse_timestamp_str(ts_str: str) -> float:
    """Parse 'MM:SS' or 'SS' into total seconds."""
    parts = ts_str.strip().split(":")
    if len(parts) == 2:
        return float(parts[0]) * 60.0 + float(parts[1])
    elif len(parts) == 3:
        return float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
    return float(parts[0])


def review_and_edit_report(
    report_data: IncidentReportData,
    pdf_path: Optional[Path],
    cfg: AppConfig,
    allow_fallback: bool,
) -> Optional[IncidentReportData]:
    """Interactively review, edit, or regenerate slide text and title before rendering."""
    while True:
        print("\n" + "-" * 60)
        print("REVIEW GENERATED TEXT")
        print("-" * 60)
        for i, screen in enumerate(report_data.explanation_screens, 1):
            print(f"Slide {i}: {screen.body_text}")
        print(f"YouTube Title: {report_data.suggested_youtube_title}")
        print("-" * 60)

        choice = input("[a]pprove / [e]dit slides / [r]egenerate with feedback / [q]uit (default: a): ").strip().lower()

        if choice in ("", "a", "approve"):
            return report_data

        if choice in ("q", "quit"):
            return None

        if choice in ("e", "edit"):
            updated_screens: List[ExplanationScreen] = []
            total_screens = len(report_data.explanation_screens)
            for i, screen in enumerate(report_data.explanation_screens, 1):
                prompt_msg = f"Slide {i} (Enter to keep"
                if total_screens > 1:
                    prompt_msg += ", '-' to remove"
                prompt_msg += f") [{screen.body_text}]: "
                new_text = input(prompt_msg).strip()
                if new_text == "-" and total_screens > 1:
                    total_screens -= 1
                    continue
                if new_text:
                    updated_screens.append(ExplanationScreen(heading="", body_text=new_text))
                else:
                    updated_screens.append(screen)

            if len(updated_screens) == 1:
                add_text = input("Add Slide 2? (Enter text to add, or Enter to skip): ").strip()
                if add_text:
                    updated_screens.append(ExplanationScreen(heading="", body_text=add_text))

            report_data.explanation_screens = updated_screens

            new_title = input(f"YouTube Title (Enter to keep) [{report_data.suggested_youtube_title}]: ").strip()
            if new_title:
                report_data.suggested_youtube_title = new_title
            continue

        if choice in ("r", "regenerate"):
            if pdf_path is None or not pdf_path.is_file():
                print("Cannot regenerate: source PDF path is unavailable.")
                continue
            feedback = input("Enter revision feedback for Gemini: ").strip()
            if not feedback:
                print("No feedback entered; keeping current text.")
                continue
            logger.info("Regenerating text with Gemini API (%s)...", cfg.gemini_model)
            report_data = parse_police_report(
                pdf_path=pdf_path,
                model=cfg.gemini_model,
                api_key=cfg.gemini_api_key,
                allow_fallback=allow_fallback,
                user_feedback=feedback,
                channel_settings=cfg.channel,
            )
            continue

        print(f"Unrecognized choice '{choice}'. Please enter a, e, r, or q.")


def save_metadata_files(
    cfg: AppConfig,
    ref: str,
    report_data: IncidentReportData,
    matched_video: Path,
    pdf_path: Optional[Path],
    incident_ts: Optional[float],
    thumbnail_ts: Optional[float],
    existing_meta: Optional[dict] = None,
) -> tuple[Path, Path, dict]:
    """Persist <ref>_metadata.json (atomically), <ref>_youtube_details.txt, and review_state backup."""
    cfg.ensure_output_dir()
    meta_json_path = cfg.output_dir / f"{ref}_metadata.json"
    meta_txt_path = cfg.output_dir / f"{ref}_youtube_details.txt"

    meta_dict = report_data.to_dict() if hasattr(report_data, "to_dict") else report_data.model_dump()
    if isinstance(existing_meta, dict):
        for key in ("youtube", "youtube_short"):
            if isinstance(existing_meta.get(key), dict):
                meta_dict[key] = existing_meta[key]
    meta_dict["source_video"] = str(matched_video)
    meta_dict["source_pdf"] = str(pdf_path) if pdf_path else None
    meta_dict["incident_timestamp"] = incident_ts
    if thumbnail_ts is not None:
        meta_dict["thumbnail_timestamp"] = thumbnail_ts
    atomic_write_json(meta_json_path, meta_dict)

    with open(meta_txt_path, "w", encoding="utf-8") as f:
        f.write(f"TITLE:\n{report_data.suggested_youtube_title}\n\n")
        f.write(f"DESCRIPTION:\n{report_data.suggested_youtube_description}\n\n")
        f.write("INCIDENT DETAILS:\n")
        f.write(f"Date: {report_data.incident_date}\n")
        f.write(f"Location: {report_data.location}\n")
        f.write(f"Vehicle: {report_data.vehicle_registration}\n")
        f.write(f"Report Ref: {report_data.report_reference}\n")

    if getattr(report_data, "source_type", "police_report") != "police_report":
        try:
            upsert_review_record(cfg.review.state_file, ref, meta_dict)
        except Exception as exc:
            logger.warning("Could not update review state backup (%s): %s", cfg.review.state_file, exc)

    return meta_json_path, meta_txt_path, meta_dict


def render_video_pipeline(
    cfg: AppConfig,
    ref: str,
    report_data: IncidentReportData,
    matched_video: Path,
    props: VideoProperties,
    incident_ts: float,
    teaser_start: Optional[float] = None,
    teaser_end: Optional[float] = None,
) -> Path:
    """Render explanation cards, teaser, and final 3-part <ref>_completed.mp4."""
    for thumb_ext in (".jpg", ".jpeg", ".png"):
        stale_thumb = cfg.output_dir / f"{ref}_thumbnail{thumb_ext}"
        if stale_thumb.is_file():
            stale_thumb.unlink()
            logger.info("Removed stale thumbnail: %s", stale_thumb.name)

    with tempfile.TemporaryDirectory(prefix="cycling_video_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)

        logger.info("Rendering %d explanation card image(s)...", len(report_data.explanation_screens))
        card_images = render_explanation_cards(
            screens=report_data.explanation_screens,
            output_dir=tmp_dir / "cards",
            report=report_data,
            width=props.width,
            height=props.height,
            bg_color=cfg.video.card_background_color,
            text_color=cfg.video.card_text_color,
            accent_color=cfg.video.card_accent_color,
            font_path=cfg.video.card_font_path,
        )

        if teaser_start is not None and teaser_end is not None and teaser_end > teaser_start:
            logger.info(
                "Extracting dynamic teaser clip (%.1fs to %.1fs, duration %.1fs)...",
                teaser_start,
                teaser_end,
                teaser_end - teaser_start,
            )
        else:
            logger.info(
                "Extracting teaser clip (%.1fs before to %.1fs after incident at %.1fs)...",
                cfg.video.teaser_before_seconds,
                cfg.video.teaser_after_seconds,
                incident_ts,
            )
        teaser_clip_path = tmp_dir / "part1_teaser.mp4"
        create_teaser_clip(
            source_video=matched_video,
            output_path=teaser_clip_path,
            incident_time=incident_ts,
            before_seconds=cfg.video.teaser_before_seconds,
            after_seconds=cfg.video.teaser_after_seconds,
            props=props,
            start_seconds=teaser_start,
            end_seconds=teaser_end,
        )

        card_clip_paths: List[Path] = []
        for i, card_img in enumerate(card_images, 1):
            logger.info("Encoding explanation card %d to video segment...", i)
            card_clip = tmp_dir / f"part2_card_{i}.mp4"
            create_card_clip(
                card_image=card_img,
                output_path=card_clip,
                duration=cfg.video.screen_duration_seconds,
                props=props,
            )
            card_clip_paths.append(card_clip)

        slow_mo_clip_path: Optional[Path] = None
        if cfg.video.slow_mo_enabled:
            logger.info(
                "Extracting slow-motion replay (%.1fs before to %.1fs after at %.2fx speed)...",
                cfg.video.slow_mo_before_seconds,
                cfg.video.slow_mo_after_seconds,
                cfg.video.slow_mo_speed,
            )
            slow_mo_clip_path = tmp_dir / "part3_slow_mo.mp4"
            create_slow_mo_clip(
                source_video=matched_video,
                output_path=slow_mo_clip_path,
                incident_time=incident_ts,
                before_seconds=cfg.video.slow_mo_before_seconds,
                after_seconds=cfg.video.slow_mo_after_seconds,
                speed=cfg.video.slow_mo_speed,
                props=props,
            )

        full_clip_start: Optional[float] = None
        full_clip_duration: Optional[float] = None
        if cfg.video.max_full_clip_seconds > 0 and props.duration > cfg.video.max_full_clip_seconds:
            full_clip_start, full_clip_duration = compute_full_clip_bounds(
                duration=props.duration,
                incident_time=incident_ts,
                max_seconds=cfg.video.max_full_clip_seconds,
            )
            logger.info(
                "Limiting full clip from %.1fs to %.1fs (%.1fs–%.1fs centered around %.1fs)...",
                props.duration,
                full_clip_duration,
                full_clip_start,
                full_clip_start + full_clip_duration,
                incident_ts,
            )

        output_video_path = cfg.output_dir / f"{ref}_completed.mp4"
        logger.info("Assembling completed video into %s...", output_video_path)
        assemble_video(
            teaser_clip=teaser_clip_path,
            card_clips=card_clip_paths,
            full_source_clip=matched_video,
            output_path=output_video_path,
            props=props,
            slow_mo_clip=slow_mo_clip_path,
            full_clip_start=full_clip_start,
            full_clip_duration=full_clip_duration,
        )

        if cfg.shorts.enabled:
            short_backdrop_path = tmp_dir / "short_backdrop.png"
            _, short_layout = render_short_backdrop(
                screens=report_data.explanation_screens,
                output_path=short_backdrop_path,
                width=cfg.shorts.width,
                height=cfg.shorts.height,
                bg_color=cfg.video.card_background_color,
                text_color=cfg.video.card_text_color,
                font_path=cfg.video.card_font_path,
                cta_text=cfg.shorts.cta_text,
                cta_bg_color=cfg.shorts.cta_bg_color,
            )
            short_output_path = cfg.output_dir / f"{ref}_short.mp4"
            short_slow_mo = slow_mo_clip_path if cfg.shorts.include_slow_mo else None
            logger.info(
                "Assembling YouTube Short (%dx%d) into %s...",
                cfg.shorts.width,
                cfg.shorts.height,
                short_output_path,
            )
            assemble_short_video(
                backdrop_image=short_backdrop_path,
                teaser_clip=teaser_clip_path,
                output_path=short_output_path,
                props=props,
                slow_mo_clip=short_slow_mo,
                width=short_layout.width,
                height=short_layout.height,
                video_y=short_layout.video_y,
                video_height=short_layout.video_height,
                bg_color=cfg.video.card_background_color,
                max_duration=cfg.shorts.max_duration_seconds,
            )

    return output_video_path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Semi-automated YouTube cycling incident video generator."
    )
    parser.add_argument(
        "report_ref",
        nargs="?",
        help="Police report reference number (optional when using --video or --from-metadata).",
    )
    parser.add_argument(
        "--reports-dir",
        help="Path to folder containing police report PDFs.",
    )
    parser.add_argument(
        "--videos-dir",
        help="Path to folder containing raw 2-4 minute clip files.",
    )
    parser.add_argument(
        "--output-dir",
        help="Path to output directory for completed videos.",
    )
    parser.add_argument(
        "--config",
        help="Path to custom config.yaml file.",
    )
    parser.add_argument(
        "--model",
        help="Override Gemini model (e.g. gemini-3.8-flash or gemini-3.5-flash-lite).",
    )
    parser.add_argument(
        "--incident-time",
        help="Override incident timestamp in clip (seconds or MM:SS, e.g. 01:30).",
    )
    parser.add_argument(
        "--thumbnail-time",
        help="Override thumbnail timestamp in clip (seconds or MM:SS; defaults to detected peak or --incident-time).",
    )
    parser.add_argument(
        "--no-auto-timestamp",
        action="store_true",
        help="Skip Gemini video analysis for refining the incident timestamp.",
    )
    parser.add_argument(
        "--teaser-before",
        type=float,
        help="Seconds of footage before incident to include in teaser.",
    )
    parser.add_argument(
        "--teaser-after",
        type=float,
        help="Seconds of footage after incident to include in teaser.",
    )
    parser.add_argument(
        "--screen-duration",
        type=float,
        help="Duration in seconds for each explanation screen.",
    )
    parser.add_argument(
        "--no-slow-mo",
        action="store_true",
        help="Disable the brief slow-motion replay after the explanation screens.",
    )
    parser.add_argument(
        "--no-short",
        action="store_true",
        help="Skip rendering the 9:16 YouTube Short (<ref>_short.mp4).",
    )
    parser.add_argument(
        "--max-full-clip-seconds",
        type=float,
        help="Maximum duration in seconds for the full clip section (default: 240s; 0 disables trimming).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse report and find video without rendering video files.",
    )
    parser.add_argument(
        "--offline-fallback",
        action="store_true",
        help="Allow offline regex fallback if GEMINI_API_KEY or google-genai is unavailable.",
    )
    parser.add_argument(
        "--from-metadata",
        help="Path to an existing <ref>_metadata.json file to render from without calling Gemini.",
    )
    parser.add_argument(
        "--pdf",
        help="Exact path to a specific police report PDF (skips folder lookup).",
    )
    parser.add_argument(
        "--video",
        help="Path to an unreported video clip (infers incident intent with Gemini when no police report exists).",
    )
    parser.add_argument(
        "--user-note",
        help="Plain-English note describing what happened in --video (generates slides/title directly).",
    )
    parser.add_argument(
        "--confidence-threshold",
        type=float,
        help="Override inference confidence threshold for auto-rendering (default: 0.80).",
    )
    parser.add_argument(
        "--always-review",
        action="store_true",
        help="Queue inferred video for web review regardless of confidence.",
    )
    parser.add_argument(
        "--force-render",
        action="store_true",
        help="Render MP4 even if inference status is needs_review.",
    )
    parser.add_argument(
        "--review-state-file",
        help="Override path to video_review_state.json backup file.",
    )
    parser.add_argument(
        "--show-sanitized-text",
        action="store_true",
        help="Print the exact PII-stripped text extracted from the PDF that is sent to Gemini.",
    )
    parser.add_argument(
        "--review-text",
        action="store_true",
        help="Prompt to approve, edit, or regenerate generated slide text before rendering.",
    )
    parser.add_argument(
        "--no-review-text",
        action="store_true",
        help="Skip interactive text review even if review_text is enabled in config.",
    )
    parser.add_argument(
        "--upload",
        action="store_true",
        help="Upload and schedule the rendered video to YouTube immediately after rendering.",
    )
    parser.add_argument(
        "--publish-at",
        help="Explicit UTC/ISO publish time when using --upload (otherwise auto-schedules next daily slot).",
    )
    parser.add_argument(
        "--draft-only",
        action="store_true",
        help="When using --upload, upload as an unscheduled private draft.",
    )
    parser.add_argument(
        "--no-thumbnail",
        action="store_true",
        help="When using --upload, skip thumbnail generation/upload.",
    )
    parser.add_argument(
        "--delete-mp4-after-upload",
        action="store_true",
        help="When using --upload, delete the rendered MP4 after a successful upload.",
    )
    parser.add_argument(
        "--force-upload",
        action="store_true",
        help="When using --upload, re-upload even if already present in youtube_upload_state.json.",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )

    args = parser.parse_args(argv)

    if args.verbose:
        logger.setLevel(logging.DEBUG)

    if not args.report_ref and not args.video and not args.from_metadata:
        parser.error("Provide a report_ref, --video <path>, or --from-metadata <path>.")

    # 1. Load configuration
    cfg = load_config(
        config_path=args.config,
        reports_dir=args.reports_dir,
        videos_dir=args.videos_dir,
        output_dir=args.output_dir,
        model=args.model,
        review_state_file=args.review_state_file,
    )
    if args.teaser_before is not None:
        cfg.video.teaser_before_seconds = args.teaser_before
    if args.teaser_after is not None:
        cfg.video.teaser_after_seconds = args.teaser_after
    if args.screen_duration is not None:
        cfg.video.screen_duration_seconds = args.screen_duration
    if args.no_slow_mo:
        cfg.video.slow_mo_enabled = False
    if args.no_short:
        cfg.shorts.enabled = False
    if args.max_full_clip_seconds is not None:
        cfg.video.max_full_clip_seconds = args.max_full_clip_seconds
    if args.confidence_threshold is not None:
        cfg.inference.confidence_threshold = args.confidence_threshold
    if args.always_review:
        cfg.inference.always_review_unreported = True

    if args.video:
        matched_video = Path(args.video).expanduser().resolve()
        if not matched_video.is_file():
            logger.error("Specified video file does not exist: %s", matched_video)
            return 1
        ref = args.report_ref or derive_clip_id(matched_video)
        logger.info("=" * 60)
        logger.info("YouTube Cycling Video Creator (Unreported Clip Mode)")
        logger.info("Clip ID: %s", ref)
        logger.info("Source Video: %s", matched_video)
        logger.info("Output Directory: %s", cfg.output_dir)
        logger.info("=" * 60)

        props = probe_video(matched_video)
        if args.user_note:
            incident_ts = (
                parse_timestamp_str(args.incident_time)
                if args.incident_time
                else round(props.duration / 2.0, 1)
            )
            thumbnail_ts = (
                parse_timestamp_str(args.thumbnail_time)
                if args.thumbnail_time
                else incident_ts
            )
            incident_date = extract_video_incident_date(matched_video)
            if args.offline_fallback and not (cfg.gemini_api_key or os.getenv("GEMINI_API_KEY")):
                report_data = IncidentReportData(
                    report_reference=ref,
                    incident_date=incident_date,
                    video_filenames=[matched_video.name],
                    incident_timestamp_seconds=incident_ts,
                    explanation_screens=[ExplanationScreen(heading="", body_text=args.user_note.strip())],
                    suggested_youtube_title=f"Cycling Incident ({matched_video.stem})",
                    suggested_youtube_description=args.user_note.strip(),
                    source_type="manual_review",
                    review_status="approved",
                    inference=VideoInferenceMeta(
                        confidence_score=1.0,
                        confidence_level="high",
                        incident_category="other_notable",
                        inferred_summary=args.user_note.strip(),
                        user_notes=args.user_note.strip(),
                    ),
                )
            else:
                copy = generate_copy_from_notes(
                    user_notes=args.user_note,
                    source_video=matched_video,
                    incident_date=incident_date,
                    incident_timestamp=incident_ts,
                    duration=props.duration,
                    model=cfg.gemini_model,
                    api_key=cfg.gemini_api_key,
                    inspect_frames=True,
                    channel_settings=cfg.channel,
                )
                screens = [
                    ExplanationScreen.model_validate(s)
                    for s in (copy.get("explanation_screens") or [])
                    if isinstance(s, dict) and s.get("body_text")
                ] or [ExplanationScreen(heading="", body_text=args.user_note.strip())]
                report_data = IncidentReportData(
                    report_reference=ref,
                    incident_date=incident_date,
                    vehicle_registration=copy.get("vehicle_registration"),
                    vehicle_details=copy.get("vehicle_details"),
                    video_filenames=[matched_video.name],
                    incident_timestamp_seconds=incident_ts,
                    explanation_screens=screens,
                    suggested_youtube_title=copy.get("suggested_youtube_title") or f"Cycling Incident ({matched_video.stem})",
                    suggested_youtube_description=copy.get("suggested_youtube_description") or "",
                    source_type="manual_review",
                    review_status="approved",
                    inference=VideoInferenceMeta(
                        confidence_score=1.0,
                        confidence_level="high",
                        incident_category="other_notable",
                        inferred_summary=args.user_note.strip(),
                        user_notes=args.user_note.strip(),
                        analysis_model=copy.get("analysis_model"),
                    ),
                )
        else:
            report_data, incident_ts, thumbnail_ts = analyze_unreported_video(
                source_video=matched_video,
                clip_id=ref,
                props=props,
                cfg=cfg,
                allow_fallback=args.offline_fallback,
            )
            if args.incident_time:
                incident_ts = parse_timestamp_str(args.incident_time)
                report_data.incident_timestamp_seconds = incident_ts
            if args.thumbnail_time:
                thumbnail_ts = parse_timestamp_str(args.thumbnail_time)

        meta_json_path, meta_txt_path, _ = save_metadata_files(
            cfg=cfg,
            ref=ref,
            report_data=report_data,
            matched_video=matched_video,
            pdf_path=None,
            incident_ts=incident_ts,
            thumbnail_ts=thumbnail_ts,
        )
        logger.info("Saved YouTube metadata to %s and %s", meta_json_path, meta_txt_path)

        if args.dry_run:
            logger.info("Dry-run requested (review_status=%s). Skipping video rendering.", report_data.review_status)
            return 0

        if report_data.review_status == "needs_review" and not args.force_render:
            reasons = ", ".join(report_data.inference.uncertainty_reasons) if report_data.inference else ""
            logger.info(
                "Clip '%s' queued for review (needs_review%s). Run 'cycling-video-review' to inspect and approve.",
                ref,
                f": {reasons}" if reasons else "",
            )
            return 0

        output_video_path = render_video_pipeline(
            cfg=cfg,
            ref=ref,
            report_data=report_data,
            matched_video=matched_video,
            props=props,
            incident_ts=incident_ts,
        )
        logger.info("=" * 60)
        logger.info("SUCCESS! Completed YouTube video created: %s", output_video_path)
        logger.info("=" * 60)
        if args.upload:
            from . import upload_cli
            upload_argv: List[str] = [ref, "--output-dir", str(cfg.output_dir)]
            if args.config:
                upload_argv.extend(["--config", str(args.config)])
            if args.publish_at:
                upload_argv.extend(["--publish-at", args.publish_at])
            if args.draft_only:
                upload_argv.append("--draft-only")
            if args.no_thumbnail:
                upload_argv.append("--no-thumbnail")
            if args.no_short:
                upload_argv.append("--no-shorts")
            if args.delete_mp4_after_upload:
                upload_argv.append("--delete-mp4-after-upload")
            if args.force_upload:
                upload_argv.append("--force")
            if args.verbose:
                upload_argv.append("--verbose")
            return upload_cli.main(upload_argv)
        return 0

    if not args.report_ref and args.from_metadata:
        args.report_ref = Path(args.from_metadata).stem.replace("_metadata", "")

    logger.info("=" * 60)
    logger.info("YouTube Cycling Video Creator")
    logger.info("Report Reference: %s", args.report_ref)
    logger.info("Reports Directory: %s", cfg.reports_dir)
    logger.info("Videos Directory: %s", cfg.videos_dir)
    logger.info("Output Directory: %s", cfg.output_dir)
    logger.info("=" * 60)

    # 2. Load from existing metadata JSON or Find & Parse Report PDF
    raw_meta_dict: dict = {}
    if args.from_metadata:
        meta_input_path = Path(args.from_metadata).expanduser().resolve()
        if not meta_input_path.is_file():
            logger.error("Metadata file does not exist: %s", meta_input_path)
            return 1
        logger.info("Loading incident data from metadata file: %s", meta_input_path)
        raw_meta = meta_input_path.read_text(encoding="utf-8")
        report_data = IncidentReportData.model_validate_json(raw_meta)
        raw_meta_dict = json.loads(raw_meta)
        pdf_path = Path(raw_meta_dict["source_pdf"]) if raw_meta_dict.get("source_pdf") else None
    else:
        if args.pdf:
            pdf_path = Path(args.pdf).expanduser().resolve()
            if not pdf_path.is_file():
                logger.error("Specified PDF file does not exist: %s", pdf_path)
                return 1
            logger.info("Using specified report PDF: %s", pdf_path)
        else:
            logger.info("Searching for report PDF matching '%s'...", args.report_ref)
            pdf_path = find_report_pdf(cfg.reports_dir, args.report_ref)
            if not pdf_path:
                logger.error("Could not find any PDF matching reference '%s' in %s", args.report_ref, cfg.reports_dir)
                return 1
            logger.info("Found report PDF: %s", pdf_path)

        if args.show_sanitized_text:
            sanitized_preview = extract_sanitized_report_text(pdf_path)
            logger.info("--- Sanitized Text Sent to Gemini ---\n%s\n-------------------------------------", sanitized_preview)

        # 3. Parse Report with Gemini API
        logger.info("Parsing sanitized report excerpt using Gemini API (%s)...", cfg.gemini_model)
        report_data = parse_police_report(
            pdf_path=pdf_path,
            model=cfg.gemini_model,
            api_key=cfg.gemini_api_key,
            allow_fallback=args.offline_fallback,
            channel_settings=cfg.channel,
        )

    logger.info("--- Parsed Report Details ---")
    logger.info("Date: %s", report_data.incident_date)
    logger.info("Location: %s", report_data.location)
    logger.info("Vehicle: %s (%s)", report_data.vehicle_registration, report_data.vehicle_details)
    logger.info("Referenced Videos: %s", report_data.video_filenames)
    logger.info("Explanation Screens: %d", len(report_data.explanation_screens))
    for i, s in enumerate(report_data.explanation_screens, 1):
        logger.info("  Screen %d [%s]: %s", i, s.heading, s.body_text)

    if args.review_text:
        review_enabled = True
    elif args.no_review_text:
        review_enabled = False
    else:
        review_enabled = cfg.video.review_text

    if review_enabled:
        reviewed = review_and_edit_report(
            report_data=report_data,
            pdf_path=pdf_path,
            cfg=cfg,
            allow_fallback=args.offline_fallback,
        )
        if reviewed is None:
            logger.info("Cancelled during text review. Exiting without rendering.")
            return 0
        report_data = reviewed

    # 4. Find referenced video file
    logger.info("Locating video file in %s...", cfg.videos_dir)
    matched_video: Optional[Path] = None
    if raw_meta_dict.get("source_video"):
        cand = Path(raw_meta_dict["source_video"])
        if cand.is_file():
            matched_video = cand
            logger.info("Using source_video from metadata: %s", matched_video)

    if not matched_video and report_data.video_filenames:
        matched_videos = find_all_matching_videos(
            cfg.videos_dir,
            report_data.video_filenames,
            expected_reg=report_data.vehicle_registration,
        )
        if matched_videos:
            matched_video = matched_videos[0]
            logger.info("Matched video file: %s", matched_video)

    if not matched_video:
        logger.warning("Could not find referenced video files (%s). Searching for report ref in videos...", report_data.video_filenames)
        matched_video = find_video_file(cfg.videos_dir, args.report_ref)

    if not matched_video:
        logger.error("No matching video file found in %s", cfg.videos_dir)
        return 1

    # Warn if report incident_date year conflicts with a YYYYMMDD prefix in the video filename.
    report_year_match = re.search(r"\b(20\d{2})\b", report_data.incident_date or "")
    video_year_match = re.search(r"\b(20\d{2})\d{4}\b", matched_video.name)
    if report_year_match and video_year_match and report_year_match.group(1) != video_year_match.group(1):
        logger.warning(
            "Year mismatch detected: report incident_date is '%s' (year %s) but video filename '%s' indicates year %s. Please verify the report date before uploading.",
            report_data.incident_date,
            report_year_match.group(1),
            matched_video.name,
            video_year_match.group(1),
        )

    # 5. Determine Incident Timestamp
    incident_ts = None
    thumbnail_ts = parse_timestamp_str(args.thumbnail_time) if args.thumbnail_time else None
    if thumbnail_ts is None and raw_meta_dict.get("thumbnail_timestamp") is not None:
        thumbnail_ts = float(raw_meta_dict["thumbnail_timestamp"])

    if args.incident_time:
        incident_ts = parse_timestamp_str(args.incident_time)
        logger.info("Using CLI-specified incident timestamp: %.1fs", incident_ts)
        if thumbnail_ts is None:
            thumbnail_ts = incident_ts
    elif raw_meta_dict.get("incident_timestamp") is not None:
        incident_ts = float(raw_meta_dict["incident_timestamp"])
        logger.info("Using metadata incident timestamp: %.1fs", incident_ts)
    elif report_data.incident_timestamp_seconds is not None:
        incident_ts = float(report_data.incident_timestamp_seconds)
        logger.info("Using report-extracted incident timestamp: %.1fs", incident_ts)

    # Save metadata JSON and TXT in output directory
    meta_json_path, meta_txt_path, meta_dict = save_metadata_files(
        cfg=cfg,
        ref=args.report_ref,
        report_data=report_data,
        matched_video=matched_video,
        pdf_path=pdf_path,
        incident_ts=incident_ts,
        thumbnail_ts=thumbnail_ts,
        existing_meta=raw_meta_dict,
    )
    logger.info("Saved YouTube metadata to %s and %s", meta_json_path, meta_txt_path)

    if args.dry_run:
        logger.info("Dry-run requested. Skipping video rendering.")
        return 0

    # 6. Video Assembly Pipeline
    logger.info("Probing video properties of %s...", matched_video.name)
    props = probe_video(matched_video)
    logger.info(
        "Source video: %dx%d @ %.2f fps, duration: %.1fs, audio: %s",
        props.width, props.height, props.fps, props.duration, props.has_audio
    )

    if incident_ts is None:
        # Fallback to midpoint of clip
        incident_ts = props.duration / 2.0
        logger.info("No incident timestamp specified; defaulting to clip midpoint: %.1fs", incident_ts)

    teaser_start: Optional[float] = None
    teaser_end: Optional[float] = None
    has_manual_teaser_override = bool(
        args.incident_time or args.teaser_before is not None or args.teaser_after is not None
    )
    if args.from_metadata and not has_manual_teaser_override:
        if raw_meta_dict.get("teaser_start") is not None and raw_meta_dict.get("teaser_end") is not None:
            teaser_start = float(raw_meta_dict["teaser_start"])
            teaser_end = float(raw_meta_dict["teaser_end"])
            meta_dict["teaser_start"] = teaser_start
            meta_dict["teaser_end"] = teaser_end
            atomic_write_json(meta_json_path, meta_dict)

    needs_auto_locate = (
        not args.from_metadata
        or teaser_start is None
        or teaser_end is None
        or thumbnail_ts is None
    )
    if (
        not args.incident_time
        and needs_auto_locate
        and not args.no_auto_timestamp
        and not args.offline_fallback
    ):
        located = locate_incident(
            source_video=matched_video,
            duration=props.duration,
            report_data=report_data,
            rough_timestamp=incident_ts,
            model=cfg.gemini_model,
            api_key=cfg.gemini_api_key,
        )
        if located is not None:
            incident_ts = located.incident_timestamp
            meta_dict["incident_timestamp"] = incident_ts
            meta_dict["locator_verified"] = bool(located.verified)
            if located.verification_note:
                meta_dict["locator_verification_note"] = located.verification_note
            if not located.verified:
                logger.warning(
                    "Incident locator could not confirm the exact frame for %s (%s). Review the teaser timestamp manually.",
                    args.report_ref,
                    located.verification_note or "unverified",
                )
            if thumbnail_ts is None:
                meta_dict["thumbnail_timestamp"] = located.thumbnail_timestamp
            if (
                not has_manual_teaser_override
                and located.teaser_start is not None
                and located.teaser_end is not None
            ):
                teaser_start = located.teaser_start
                teaser_end = located.teaser_end
                meta_dict["teaser_start"] = teaser_start
                meta_dict["teaser_end"] = teaser_end
            atomic_write_json(meta_json_path, meta_dict)

    if teaser_start is None or teaser_end is None:
        computed_start = max(0.0, incident_ts - cfg.video.teaser_before_seconds)
        computed_end = min(props.duration, incident_ts + cfg.video.teaser_after_seconds)
        if computed_end > computed_start:
            teaser_start = computed_start
            teaser_end = computed_end
            meta_dict["teaser_start"] = teaser_start
            meta_dict["teaser_end"] = teaser_end
            atomic_write_json(meta_json_path, meta_dict)

    output_video_path = render_video_pipeline(
        cfg=cfg,
        ref=args.report_ref,
        report_data=report_data,
        matched_video=matched_video,
        props=props,
        incident_ts=incident_ts,
        teaser_start=teaser_start,
        teaser_end=teaser_end,
    )

    logger.info("=" * 60)
    logger.info("SUCCESS! Completed YouTube video created:")
    logger.info("Video File: %s", output_video_path)
    logger.info("Metadata TXT: %s", meta_txt_path)
    logger.info("Metadata JSON: %s", meta_json_path)
    logger.info("=" * 60)

    if args.upload:
        from . import upload_cli

        upload_argv: List[str] = [
            args.report_ref,
            "--output-dir", str(cfg.output_dir),
        ]
        if args.config:
            upload_argv.extend(["--config", str(args.config)])
        if args.publish_at:
            upload_argv.extend(["--publish-at", args.publish_at])
        if args.draft_only:
            upload_argv.append("--draft-only")
        if args.no_thumbnail:
            upload_argv.append("--no-thumbnail")
        if args.no_short:
            upload_argv.append("--no-shorts")
        if args.delete_mp4_after_upload:
            upload_argv.append("--delete-mp4-after-upload")
        if args.force_upload:
            upload_argv.append("--force")
        if args.verbose:
            upload_argv.append("--verbose")

        logger.info("Starting YouTube upload for %s...", args.report_ref)
        return upload_cli.main(upload_argv)

    return 0


if __name__ == "__main__":
    sys.exit(main())
