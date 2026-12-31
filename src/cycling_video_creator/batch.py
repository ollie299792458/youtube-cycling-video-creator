"""Bulk batch runner across a folder of police report PDFs."""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import cli
from .config import load_config
from .review_state import (
    is_clip_skipped,
    load_review_state,
    restore_missing_metadata_from_review_state,
)
from .upload_state import is_uploaded, load_upload_state
from .video_finder import clear_video_index_cache, discover_unreported_videos

logger = logging.getLogger("cycling_video.batch")

_MET_REF_RE = re.compile(r"(\d{3}-\d+-\d{2}-\d{4}-[a-z]{2,4})", re.IGNORECASE)
_MET_REF_PARTS_RE = re.compile(r"^(\d{3})-(\d+)-(\d{2})-(\d{4})-([A-Za-z]{2,4})$")
_FORM_SUBMISSION_RE = re.compile(r"(formsubmission|\d{3}-\d+-\d{2}-\d{4})", re.IGNORECASE)


def _report_sort_key(ref: str, pdf_path: Path) -> Tuple[int, int, int, str, str]:
    """
    Sort structured police reports oldest-to-newest by 2-digit year, then sequence number.
    Non-standard filenames sort after dated police report refs.
    """
    match = _MET_REF_PARTS_RE.match(ref)
    if match:
        prefix, seq, yy, _, _ = match.groups()
        return (0, int(yy), int(seq), prefix, ref)
    return (1, 9999, 0, pdf_path.name.lower(), str(pdf_path))


def extract_report_ref_from_filename(pdf_path: Path) -> str:
    """Extract normalized police report reference from filename, or fall back to stem."""
    match = _MET_REF_RE.search(pdf_path.name)
    if match:
        return match.group(1).upper()
    return pdf_path.stem


def discover_report_pdfs(
    reports_dir: Path,
    pattern: str = "*.pdf",
    only_form_submissions: bool = False,
) -> List[Path]:
    """Recursively discover matching PDFs in reports_dir, sorted deterministically."""
    if not reports_dir.exists() or not reports_dir.is_dir():
        raise FileNotFoundError(f"Reports directory does not exist: {reports_dir}")

    matches = [
        p for p in reports_dir.rglob(pattern)
        if p.is_file() and p.suffix.lower() == ".pdf"
    ]
    if only_form_submissions:
        matches = [p for p in matches if _FORM_SUBMISSION_RE.search(p.name)]

    matches.sort(key=lambda p: (p.name.lower(), str(p)))
    return matches


def _deduplicate_by_ref(pdfs: List[Path]) -> List[Tuple[str, Path]]:
    """
    Pair each PDF with its extracted report reference and deduplicate by ref.
    When multiple PDFs share the same ref (e.g. a base form and an addendum),
    prefer the shorter filename (the base submission).
    """
    best_by_ref: Dict[str, Path] = {}
    ordered_refs: List[str] = []

    for pdf in pdfs:
        ref = extract_report_ref_from_filename(pdf)
        if ref not in best_by_ref:
            best_by_ref[ref] = pdf
            ordered_refs.append(ref)
        elif len(pdf.name) < len(best_by_ref[ref].name):
            best_by_ref[ref] = pdf

    return [(ref, best_by_ref[ref]) for ref in ordered_refs]


def run_batch(
    reports_dir: Path,
    videos_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    config_path: Optional[str] = None,
    model: Optional[str] = None,
    pattern: str = "*.pdf",
    only_form_submissions: bool = False,
    limit: Optional[int] = None,
    overwrite: bool = False,
    delay_seconds: float = 2.0,
    dry_run: bool = False,
    offline_fallback: bool = False,
    review_text: bool = False,
    no_review_text: bool = False,
    teaser_before: Optional[float] = None,
    teaser_after: Optional[float] = None,
    screen_duration: Optional[float] = None,
    upload: bool = False,
    max_uploads: Optional[int] = None,
    start_date: Optional[str] = None,
    draft_only: bool = False,
    no_thumbnail: bool = False,
    delete_mp4_after_upload: bool = False,
    no_short: bool = False,
    no_shorts: bool = False,
    verbose: bool = False,
) -> Dict[str, Any]:
    """Run video creation across all matching police report PDFs in reports_dir."""
    clear_video_index_cache()
    cfg = load_config(
        config_path=config_path,
        reports_dir=reports_dir,
        videos_dir=videos_dir,
        output_dir=output_dir,
        model=model,
    )
    cfg.ensure_output_dir()
    upload_state = load_upload_state(cfg.youtube.state_file)

    pdfs = discover_report_pdfs(
        cfg.reports_dir,
        pattern=pattern,
        only_form_submissions=only_form_submissions,
    )
    items = _deduplicate_by_ref(pdfs)
    items.sort(key=lambda pair: _report_sort_key(pair[0], pair[1]))

    total = len(items)
    max_to_process = max(0, limit) if limit is not None else None
    logger.info("=" * 60)
    logger.info("Bulk Cycling Video Creator")
    logger.info("Reports Directory: %s", cfg.reports_dir)
    logger.info("Videos Directory: %s", cfg.videos_dir)
    logger.info("Output Directory: %s", cfg.output_dir)
    logger.info(
        "Reports Discovered: %d (from %d matching PDFs)%s",
        total,
        len(pdfs),
        f" | Limit: {max_to_process} new" if max_to_process is not None else "",
    )
    logger.info("=" * 60)

    results: List[Dict[str, Any]] = []
    succeeded = 0
    skipped = 0
    failed = 0
    did_run_api_or_encode = False

    for idx, (ref, pdf_path) in enumerate(items, start=1):
        if max_to_process is not None and succeeded >= max_to_process:
            break

        expected_target = (
            cfg.output_dir / f"{ref}_metadata.json"
            if dry_run
            else cfg.output_dir / f"{ref}_completed.mp4"
        )

        if not overwrite and is_uploaded(upload_state, ref):
            logger.info("[%d/%d] Skipping %s (already uploaded to YouTube)", idx, total, ref)
            skipped += 1
            results.append({
                "report_ref": ref,
                "pdf": str(pdf_path),
                "status": "skipped",
                "reason": "already_uploaded",
                "elapsed_seconds": 0.0,
            })
            continue

        if not overwrite and expected_target.exists():
            logger.info("[%d/%d] Skipping %s (already exists: %s)", idx, total, ref, expected_target.name)
            skipped += 1
            results.append({
                "report_ref": ref,
                "pdf": str(pdf_path),
                "status": "skipped",
                "output": str(expected_target),
                "elapsed_seconds": 0.0,
            })
            continue

        if did_run_api_or_encode and delay_seconds > 0:
            time.sleep(delay_seconds)

        logger.info("[%d/%d] Processing %s (%s)...", idx, total, ref, pdf_path.name)
        cmd_args: List[str] = [
            ref,
            "--pdf", str(pdf_path),
            "--reports-dir", str(cfg.reports_dir),
            "--videos-dir", str(cfg.videos_dir),
            "--output-dir", str(cfg.output_dir),
        ]
        if config_path:
            cmd_args.extend(["--config", str(config_path)])
        if model:
            cmd_args.extend(["--model", model])
        if dry_run:
            cmd_args.append("--dry-run")
        if offline_fallback:
            cmd_args.append("--offline-fallback")
        if review_text:
            cmd_args.append("--review-text")
        if no_review_text:
            cmd_args.append("--no-review-text")
        if teaser_before is not None:
            cmd_args.extend(["--teaser-before", str(teaser_before)])
        if teaser_after is not None:
            cmd_args.extend(["--teaser-after", str(teaser_after)])
        if screen_duration is not None:
            cmd_args.extend(["--screen-duration", str(screen_duration)])
        if no_short:
            cmd_args.append("--no-short")
        if verbose:
            cmd_args.append("--verbose")

        started = time.monotonic()
        did_run_api_or_encode = True
        try:
            ret = cli.main(cmd_args)
            elapsed = round(time.monotonic() - started, 2)
            if ret == 0:
                succeeded += 1
                results.append({
                    "report_ref": ref,
                    "pdf": str(pdf_path),
                    "status": "ok",
                    "output": str(expected_target),
                    "elapsed_seconds": elapsed,
                })
            else:
                failed += 1
                results.append({
                    "report_ref": ref,
                    "pdf": str(pdf_path),
                    "status": "failed",
                    "error": f"CLI exited with code {ret}",
                    "elapsed_seconds": elapsed,
                })
        except BaseException as exc:
            elapsed = round(time.monotonic() - started, 2)
            if isinstance(exc, KeyboardInterrupt):
                raise
            failed += 1
            logger.exception("[%d/%d] Error processing %s: %s", idx, total, ref, exc)
            results.append({
                "report_ref": ref,
                "pdf": str(pdf_path),
                "status": "failed",
                "error": str(exc),
                "elapsed_seconds": elapsed,
            })

    summary = {
        "reports_dir": str(cfg.reports_dir),
        "videos_dir": str(cfg.videos_dir),
        "output_dir": str(cfg.output_dir),
        "dry_run": dry_run,
        "total": total,
        "succeeded": succeeded,
        "skipped": skipped,
        "failed": failed,
        "items": results,
    }

    if upload:
        from .youtube_auth import build_youtube_service
        from .youtube_uploader import upload_queued_videos

        service = (
            None
            if dry_run
            else build_youtube_service(
                client_secrets_file=cfg.youtube.client_secrets_file,
                token_file=cfg.youtube.token_file,
            )
        )
        upload_summary = upload_queued_videos(
            cfg=cfg,
            service=service,
            start_date=start_date,
            max_uploads=max_uploads,
            draft_only=draft_only,
            upload_thumbnail=False if no_thumbnail else None,
            upload_shorts=False if no_shorts else None,
            delete_mp4_after_upload=delete_mp4_after_upload,
            dry_run=dry_run,
        )
        summary["upload"] = upload_summary
        logger.info(
            "YOUTUBE UPLOAD: uploaded=%d | failed=%d | queued_total=%d",
            upload_summary["uploaded"],
            upload_summary["failed"],
            upload_summary["total_queued"],
        )

    summary_path = cfg.output_dir / "batch_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    logger.info("=" * 60)
    logger.info(
        "BATCH COMPLETE: total=%d | succeeded=%d | skipped=%d | failed=%d",
        total, succeeded, skipped, failed,
    )
    logger.info("Summary saved to: %s", summary_path)
    logger.info("=" * 60)
    return summary


def run_unreported_batch(
    videos_dir: Path,
    reports_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    config_path: Optional[str] = None,
    model: Optional[str] = None,
    limit: Optional[int] = None,
    overwrite: bool = False,
    delay_seconds: float = 2.0,
    dry_run: bool = False,
    analyze_only: bool = False,
    offline_fallback: bool = False,
    confidence_threshold: Optional[float] = None,
    review_state_file: Optional[str] = None,
    teaser_before: Optional[float] = None,
    teaser_after: Optional[float] = None,
    screen_duration: Optional[float] = None,
    upload: bool = False,
    max_uploads: Optional[int] = None,
    start_date: Optional[str] = None,
    draft_only: bool = False,
    no_thumbnail: bool = False,
    delete_mp4_after_upload: bool = False,
    no_short: bool = False,
    no_shorts: bool = False,
    verbose: bool = False,
) -> Dict[str, Any]:
    """Discover unreported videos in videos_dir, infer intent, auto-render high confidence, and queue uncertain ones."""
    clear_video_index_cache()
    cfg = load_config(
        config_path=config_path,
        reports_dir=reports_dir,
        videos_dir=videos_dir,
        output_dir=output_dir,
        model=model,
        review_state_file=review_state_file,
    )
    cfg.ensure_output_dir()
    upload_state = load_upload_state(cfg.youtube.state_file)
    review_state = load_review_state(cfg.review.state_file)
    restore_missing_metadata_from_review_state(review_state, cfg.output_dir, cfg.videos_dir)

    items = discover_unreported_videos(
        videos_dir=cfg.videos_dir,
        reports_dir=cfg.reports_dir if cfg.reports_dir.exists() else None,
        output_dir=cfg.output_dir,
    )

    total = len(items)
    max_to_process = max(0, limit) if limit is not None else None
    logger.info("=" * 60)
    logger.info("Bulk Unreported Video Analyzer")
    logger.info("Videos Directory: %s", cfg.videos_dir)
    logger.info("Output Directory: %s", cfg.output_dir)
    logger.info("Review State Backup: %s", cfg.review.state_file)
    logger.info("Unreported Clips Discovered: %d", total)
    logger.info("=" * 60)

    results: List[Dict[str, Any]] = []
    auto_rendered = 0
    needs_review = 0
    skipped = 0
    failed = 0
    processed = 0
    did_run = False

    for idx, (clip_id, video_path) in enumerate(items, start=1):
        if max_to_process is not None and processed >= max_to_process:
            break

        completed_mp4 = cfg.output_dir / f"{clip_id}_completed.mp4"
        meta_json = cfg.output_dir / f"{clip_id}_metadata.json"

        if not overwrite and is_uploaded(upload_state, clip_id):
            skipped += 1
            results.append({"clip_id": clip_id, "video": str(video_path), "status": "skipped", "reason": "already_uploaded"})
            continue

        if not overwrite and is_clip_skipped(review_state, clip_id):
            skipped += 1
            results.append({"clip_id": clip_id, "video": str(video_path), "status": "skipped", "reason": "skipped_in_review"})
            continue

        if not overwrite and completed_mp4.exists():
            skipped += 1
            results.append({"clip_id": clip_id, "video": str(video_path), "status": "skipped", "reason": "already_rendered"})
            continue

        if not overwrite and meta_json.exists():
            try:
                existing_meta = json.loads(meta_json.read_text(encoding="utf-8"))
                existing_status = existing_meta.get("review_status")
                if existing_status in {"needs_review", "skipped", "approved", "auto_approved"}:
                    skipped += 1
                    results.append({
                        "clip_id": clip_id,
                        "video": str(video_path),
                        "status": "skipped",
                        "reason": f"already_{existing_status}",
                    })
                    continue
            except Exception:
                pass

        processed += 1
        if did_run and delay_seconds > 0:
            time.sleep(delay_seconds)

        cmd_args: List[str] = [
            clip_id,
            "--video", str(video_path),
            "--videos-dir", str(cfg.videos_dir),
            "--output-dir", str(cfg.output_dir),
            "--review-state-file", str(cfg.review.state_file),
        ]
        if config_path:
            cmd_args.extend(["--config", str(config_path)])
        if model:
            cmd_args.extend(["--model", model])
        if dry_run or analyze_only:
            cmd_args.append("--dry-run")
        if offline_fallback:
            cmd_args.append("--offline-fallback")
        if confidence_threshold is not None:
            cmd_args.extend(["--confidence-threshold", str(confidence_threshold)])
        if teaser_before is not None:
            cmd_args.extend(["--teaser-before", str(teaser_before)])
        if teaser_after is not None:
            cmd_args.extend(["--teaser-after", str(teaser_after)])
        if screen_duration is not None:
            cmd_args.extend(["--screen-duration", str(screen_duration)])
        if no_short:
            cmd_args.append("--no-short")
        if verbose:
            cmd_args.append("--verbose")

        started = time.monotonic()
        did_run = True
        try:
            ret = cli.main(cmd_args)
            elapsed = round(time.monotonic() - started, 2)
            if ret != 0:
                failed += 1
                results.append({"clip_id": clip_id, "video": str(video_path), "status": "failed", "elapsed_seconds": elapsed})
                continue

            status_label = "analyzed"
            if meta_json.is_file():
                saved_meta = json.loads(meta_json.read_text(encoding="utf-8"))
                if saved_meta.get("review_status") == "needs_review":
                    needs_review += 1
                    status_label = "needs_review"
                elif completed_mp4.is_file():
                    auto_rendered += 1
                    status_label = "auto_rendered"
            results.append({
                "clip_id": clip_id,
                "video": str(video_path),
                "status": status_label,
                "elapsed_seconds": elapsed,
            })
        except BaseException as exc:
            if isinstance(exc, KeyboardInterrupt):
                raise
            failed += 1
            logger.exception("[%d/%d] Error analyzing %s: %s", idx, total, clip_id, exc)
            results.append({"clip_id": clip_id, "video": str(video_path), "status": "failed", "error": str(exc)})

    summary: Dict[str, Any] = {
        "mode": "unreported",
        "videos_dir": str(cfg.videos_dir),
        "output_dir": str(cfg.output_dir),
        "review_state_file": str(cfg.review.state_file),
        "dry_run": dry_run or analyze_only,
        "total": total,
        "auto_rendered": auto_rendered,
        "needs_review": needs_review,
        "skipped": skipped,
        "failed": failed,
        "items": results,
    }

    if upload:
        from .youtube_auth import build_youtube_service
        from .youtube_uploader import upload_queued_videos

        service = None if (dry_run or analyze_only) else build_youtube_service(
            client_secrets_file=cfg.youtube.client_secrets_file,
            token_file=cfg.youtube.token_file,
        )
        summary["upload"] = upload_queued_videos(
            cfg=cfg,
            service=service,
            start_date=start_date,
            max_uploads=max_uploads,
            draft_only=draft_only,
            upload_thumbnail=False if no_thumbnail else None,
            upload_shorts=False if no_shorts else None,
            delete_mp4_after_upload=delete_mp4_after_upload,
            dry_run=dry_run or analyze_only,
        )

    summary_path = cfg.output_dir / "batch_summary.json"
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    logger.info(
        "UNREPORTED BATCH COMPLETE: total=%d | auto_rendered=%d | needs_review=%d | skipped=%d | failed=%d",
        total, auto_rendered, needs_review, skipped, failed,
    )
    return summary


def run_render_approved_batch(
    output_dir: Optional[Path] = None,
    videos_dir: Optional[Path] = None,
    config_path: Optional[str] = None,
    review_state_file: Optional[str] = None,
    overwrite: bool = False,
    dry_run: bool = False,
    upload: bool = False,
    max_uploads: Optional[int] = None,
    start_date: Optional[str] = None,
    draft_only: bool = False,
    no_thumbnail: bool = False,
    delete_mp4_after_upload: bool = False,
    no_short: bool = False,
    no_shorts: bool = False,
    verbose: bool = False,
) -> Dict[str, Any]:
    """Render all clips in output_dir marked review_status='approved' (or 'auto_approved') without a completed MP4."""
    cfg = load_config(
        config_path=config_path,
        videos_dir=videos_dir,
        output_dir=output_dir,
        review_state_file=review_state_file,
    )
    cfg.ensure_output_dir()
    upload_state = load_upload_state(cfg.youtube.state_file)
    review_state = load_review_state(cfg.review.state_file)
    restore_missing_metadata_from_review_state(review_state, cfg.output_dir, cfg.videos_dir)

    meta_files = sorted(cfg.output_dir.glob("*_metadata.json"))
    rendered = 0
    skipped = 0
    failed = 0
    results: List[Dict[str, Any]] = []

    for meta_path in meta_files:
        ref = meta_path.name[: -len("_metadata.json")]
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if meta.get("review_status") not in {"approved", "auto_approved"}:
            continue
        if not overwrite and (is_uploaded(upload_state, ref) or (cfg.output_dir / f"{ref}_completed.mp4").is_file()):
            skipped += 1
            continue

        cmd_args = [
            ref,
            "--from-metadata", str(meta_path),
            "--videos-dir", str(cfg.videos_dir),
            "--output-dir", str(cfg.output_dir),
            "--review-state-file", str(cfg.review.state_file),
        ]
        if config_path:
            cmd_args.extend(["--config", str(config_path)])
        if dry_run:
            cmd_args.append("--dry-run")
        if no_short:
            cmd_args.append("--no-short")
        if verbose:
            cmd_args.append("--verbose")

        ret = cli.main(cmd_args)
        if ret == 0:
            rendered += 1
            results.append({"clip_id": ref, "status": "rendered"})
        else:
            failed += 1
            results.append({"clip_id": ref, "status": "failed"})

    summary: Dict[str, Any] = {
        "mode": "render_approved",
        "rendered": rendered,
        "skipped": skipped,
        "failed": failed,
        "items": results,
    }
    if upload:
        from .youtube_auth import build_youtube_service
        from .youtube_uploader import upload_queued_videos

        service = None if dry_run else build_youtube_service(
            client_secrets_file=cfg.youtube.client_secrets_file,
            token_file=cfg.youtube.token_file,
        )
        summary["upload"] = upload_queued_videos(
            cfg=cfg,
            service=service,
            start_date=start_date,
            max_uploads=max_uploads,
            draft_only=draft_only,
            upload_thumbnail=False if no_thumbnail else None,
            upload_shorts=False if no_shorts else None,
            delete_mp4_after_upload=delete_mp4_after_upload,
            dry_run=dry_run,
        )
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    parser = argparse.ArgumentParser(
        description="Run cycling video generation in bulk across a folder of police report PDFs."
    )
    parser.add_argument(
        "reports_dir_pos",
        nargs="?",
        help="Optional path to police reports folder (overrides config.yaml).",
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
        "--pattern",
        default="*.pdf",
        help="Glob pattern for discovering PDFs in reports_dir (default: *.pdf).",
    )
    parser.add_argument(
        "--only-form-submissions",
        action="store_true",
        help="Only process police report form submission PDFs (skips warning letters/complaints).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="Maximum number of unique reports to process in this run.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Re-process reports even if output already exists.",
    )
    parser.add_argument(
        "--delay-seconds",
        type=float,
        default=2.0,
        help="Seconds to pause between Gemini API / encode runs (default: 2.0).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse reports and match videos without rendering MP4 files.",
    )
    parser.add_argument(
        "--offline-fallback",
        action="store_true",
        help="Allow offline regex fallback if GEMINI_API_KEY or google-genai is unavailable.",
    )
    parser.add_argument(
        "--review-text",
        action="store_true",
        help="Prompt to approve/edit generated slide text for each report.",
    )
    parser.add_argument(
        "--no-review-text",
        action="store_true",
        help="Skip interactive text review even if enabled in config.",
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
        "--upload",
        action="store_true",
        help="After batch rendering, automatically upload and schedule queued videos to YouTube.",
    )
    parser.add_argument(
        "--max-uploads",
        type=int,
        help="Maximum videos to upload when --upload is set (default from config).",
    )
    parser.add_argument(
        "--start-date",
        help="Earliest local publish date (YYYY-MM-DD) when --upload is set.",
    )
    parser.add_argument(
        "--draft-only",
        action="store_true",
        help="Upload as unscheduled private drafts when --upload is set.",
    )
    parser.add_argument(
        "--no-thumbnail",
        action="store_true",
        help="Skip thumbnail generation/upload when --upload is set.",
    )
    parser.add_argument(
        "--delete-mp4-after-upload",
        action="store_true",
        help="Delete rendered <ref>_completed.mp4 from output_dir after successful upload.",
    )
    parser.add_argument(
        "--no-short",
        action="store_true",
        help="Skip rendering 9:16 YouTube Shorts (<ref>_short.mp4).",
    )
    parser.add_argument(
        "--no-shorts",
        action="store_true",
        help="Skip uploading 9:16 YouTube Shorts when --upload is set.",
    )
    parser.add_argument(
        "--unreported",
        action="store_true",
        help="Discover and process videos in videos_dir that have no matching police report PDF.",
    )
    parser.add_argument(
        "--analyze-only",
        action="store_true",
        help="With --unreported, infer metadata and populate the review queue without rendering MP4s.",
    )
    parser.add_argument(
        "--render-approved",
        action="store_true",
        help="Render all clips approved in the web review app that do not yet have a completed MP4.",
    )
    parser.add_argument(
        "--confidence-threshold",
        type=float,
        help="Override inference confidence threshold for auto-rendering (default: 0.80).",
    )
    parser.add_argument(
        "--review-state-file",
        help="Override path to video_review_state.json backup file.",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )

    args = parser.parse_args(argv)
    if args.verbose:
        logger.setLevel(logging.DEBUG)

    resolved_reports_dir = args.reports_dir or args.reports_dir_pos

    try:
        cfg = load_config(
            config_path=args.config,
            reports_dir=resolved_reports_dir,
            videos_dir=args.videos_dir,
            output_dir=args.output_dir,
            model=args.model,
            review_state_file=args.review_state_file,
        )
        if args.render_approved:
            run_render_approved_batch(
                output_dir=cfg.output_dir,
                videos_dir=cfg.videos_dir,
                config_path=args.config,
                review_state_file=args.review_state_file,
                overwrite=args.overwrite,
                dry_run=args.dry_run,
                upload=args.upload,
                max_uploads=args.max_uploads,
                start_date=args.start_date,
                draft_only=args.draft_only,
                no_thumbnail=args.no_thumbnail,
                delete_mp4_after_upload=args.delete_mp4_after_upload,
                no_short=args.no_short,
                no_shorts=args.no_shorts,
                verbose=args.verbose,
            )
        elif args.unreported:
            run_unreported_batch(
                videos_dir=cfg.videos_dir,
                reports_dir=cfg.reports_dir,
                output_dir=cfg.output_dir,
                config_path=args.config,
                model=args.model,
                limit=args.limit,
                overwrite=args.overwrite,
                delay_seconds=args.delay_seconds,
                dry_run=args.dry_run,
                analyze_only=args.analyze_only,
                offline_fallback=args.offline_fallback,
                confidence_threshold=args.confidence_threshold,
                review_state_file=args.review_state_file,
                teaser_before=args.teaser_before,
                teaser_after=args.teaser_after,
                screen_duration=args.screen_duration,
                upload=args.upload,
                max_uploads=args.max_uploads,
                start_date=args.start_date,
                draft_only=args.draft_only,
                no_thumbnail=args.no_thumbnail,
                delete_mp4_after_upload=args.delete_mp4_after_upload,
                no_short=args.no_short,
                no_shorts=args.no_shorts,
                verbose=args.verbose,
            )
        else:
            run_batch(
            reports_dir=cfg.reports_dir,
            videos_dir=cfg.videos_dir,
            output_dir=cfg.output_dir,
            config_path=args.config,
            model=args.model,
            pattern=args.pattern,
            only_form_submissions=args.only_form_submissions,
            limit=args.limit,
            overwrite=args.overwrite,
            delay_seconds=args.delay_seconds,
            dry_run=args.dry_run,
            offline_fallback=args.offline_fallback,
            review_text=args.review_text,
            no_review_text=args.no_review_text,
            teaser_before=args.teaser_before,
            teaser_after=args.teaser_after,
            screen_duration=args.screen_duration,
            upload=args.upload,
            max_uploads=args.max_uploads,
            start_date=args.start_date,
            draft_only=args.draft_only,
            no_thumbnail=args.no_thumbnail,
            delete_mp4_after_upload=args.delete_mp4_after_upload,
            no_short=args.no_short,
            no_shorts=args.no_shorts,
            verbose=args.verbose,
        )
    except FileNotFoundError as exc:
        logger.error("%s", exc)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
