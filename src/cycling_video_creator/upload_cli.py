"""CLI entry point for automated YouTube scheduling and upload."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional
from zoneinfo import ZoneInfo

from .config import load_config
from .scheduler import parse_publish_time, parse_utc_timestamp
from .upload_state import seed_upload
from .youtube_auth import build_youtube_service, get_credentials
from .youtube_uploader import update_uploaded_metadata, upload_queued_videos

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("cycling_video.upload")


def _format_local_slot(publish_at: str, tz_name: str) -> str:
    if not publish_at or publish_at.startswith("DRAFT"):
        return publish_at
    dt = parse_utc_timestamp(publish_at).astimezone(ZoneInfo(tz_name))
    return dt.strftime("%Y-%m-%d %H:%M %Z")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Upload and schedule rendered cycling videos to YouTube."
    )
    parser.add_argument(
        "report_ref",
        nargs="?",
        help="Optional single report reference to upload (defaults to all queued in output_dir).",
    )
    parser.add_argument("--config", help="Path to custom config.yaml file.")
    parser.add_argument("--output-dir", help="Override output directory containing rendered MP4s.")
    parser.add_argument("--state-file", help="Override path to youtube_upload_state.json.")
    parser.add_argument("--max-uploads", type=int, help="Maximum videos to upload in this run.")
    parser.add_argument("--start-date", help="Earliest local date (YYYY-MM-DD) for scheduling.")
    parser.add_argument("--publish-at", help="Explicit UTC/ISO publish time for a single video.")
    parser.add_argument("--draft-only", action="store_true", help="Upload as unscheduled private drafts.")
    parser.add_argument("--publish-now", action="store_true", help="Upload as public immediately (no schedule).")
    parser.add_argument("--no-thumbnail", action="store_true", help="Skip thumbnail generation/upload.")
    parser.add_argument("--no-shorts", action="store_true", help="Skip uploading companion YouTube Shorts.")
    parser.add_argument("--shorts-only", action="store_true", help="Upload only pending YouTube Shorts (<ref>_short.mp4).")
    parser.add_argument(
        "--update-metadata",
        action="store_true",
        help="Update title, description, and tags of already-uploaded videos (and Shorts) in-place on YouTube.",
    )
    parser.add_argument(
        "--delete-mp4-after-upload",
        action="store_true",
        help="Delete rendered <ref>_completed.mp4 from output_dir after successful upload.",
    )
    parser.add_argument("--force", action="store_true", help="Re-upload even if already in upload state.")
    parser.add_argument("--dry-run", action="store_true", help="Preview schedule without uploading.")
    parser.add_argument("--auth-only", action="store_true", help="Run OAuth 2.0 setup and exit.")
    parser.add_argument(
        "--open-browser",
        action="store_true",
        help="Attempt to open the OAuth browser window automatically (disabled by default for WSL).",
    )
    parser.add_argument(
        "--seed",
        metavar="REPORT_REF",
        help="Seed an already-uploaded video into upload_state.json and exit.",
    )
    parser.add_argument(
        "--published-at",
        help="UTC/ISO publish timestamp for --seed (defaults to today at configured publish_time).",
    )
    parser.add_argument("--video-id", help="Optional YouTube video ID for --seed.")
    parser.add_argument("--title", default="", help="Optional video title for --seed.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging.")

    args = parser.parse_args(argv)
    if args.verbose:
        logger.setLevel(logging.DEBUG)

    cfg = load_config(config_path=args.config, output_dir=args.output_dir)
    if args.state_file:
        cfg.youtube.state_file = Path(args.state_file).expanduser()

    if args.seed:
        if args.published_at:
            published_at = args.published_at
        else:
            tz = ZoneInfo(cfg.youtube.timezone)
            now_local = datetime.now(tz)
            hour, minute = parse_publish_time(cfg.youtube.publish_time)
            slot_local = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
            published_at = slot_local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        seed_title = args.title
        if not seed_title:
            meta_file = cfg.output_dir / f"{args.seed}_metadata.json"
            if meta_file.is_file():
                try:
                    seed_title = json.loads(meta_file.read_text(encoding="utf-8")).get(
                        "suggested_youtube_title", ""
                    )
                except Exception:
                    pass

        entry = seed_upload(
            state_file=cfg.youtube.state_file,
            report_ref=args.seed,
            published_at=published_at,
            video_id=args.video_id,
            title=seed_title,
        )
        logger.info(
            "Seeded %s -> %s in %s",
            args.seed,
            entry["publish_at"],
            cfg.youtube.state_file,
        )
        return 0

    if args.auth_only:
        get_credentials(
            client_secrets_file=cfg.youtube.client_secrets_file,
            token_file=cfg.youtube.token_file,
            open_browser=args.open_browser,
        )
        logger.info("YouTube OAuth credentials verified.")
        return 0

    service = None
    if not args.dry_run:
        service = build_youtube_service(
            client_secrets_file=cfg.youtube.client_secrets_file,
            token_file=cfg.youtube.token_file,
            open_browser=args.open_browser,
        )

    if args.update_metadata:
        summary = update_uploaded_metadata(
            cfg=cfg,
            service=service,
            only_ref=args.report_ref,
            include_regular=not args.shorts_only,
            include_shorts=not args.no_shorts,
            dry_run=args.dry_run,
        )
        print("\n" + "=" * 60)
        if args.dry_run:
            print(f"DRY RUN METADATA UPDATE: {len(summary['items'])} video(s)")
        else:
            print(
                f"METADATA UPDATE COMPLETE: updated={summary['updated']} | "
                f"unchanged={summary['unchanged']} | not_found={summary['not_found']} | "
                f"failed={summary['failed']}"
            )
        print(f"State file: {summary['state_file']}")
        if summary["items"]:
            print("-" * 60)
            for item in summary["items"]:
                label = f"{item['report_ref']} [SHORT]" if item.get("is_short") else item["report_ref"]
                vid = item.get("video_id") or "-"
                print(f"  {label} | {vid} | {item['status']} | {item.get('title', '')}")
        print("=" * 60)
        return 1 if summary["failed"] > 0 or summary["quota_stopped"] else 0

    summary = upload_queued_videos(
        cfg=cfg,
        service=service,
        only_ref=args.report_ref,
        explicit_publish_at=args.publish_at,
        start_date=args.start_date,
        max_uploads=args.max_uploads,
        draft_only=args.draft_only,
        publish_now=args.publish_now,
        upload_thumbnail=False if args.no_thumbnail else None,
        upload_shorts=False if args.no_shorts else None,
        shorts_only=args.shorts_only,
        delete_mp4_after_upload=args.delete_mp4_after_upload,
        force=args.force,
        dry_run=args.dry_run,
    )

    print("\n" + "=" * 60)
    if args.dry_run:
        print(f"DRY RUN: {summary['selected']} of {summary['total_queued']} queued video(s)")
        print(f"State file: {summary['state_file']}")
        print("-" * 60)
        for item in summary["items"]:
            local_str = _format_local_slot(item["publish_at"], cfg.youtube.timezone)
            label = f"{item['report_ref']} [SHORT]" if item.get("shorts_only") else item["report_ref"]
            print(f"  {label} | {local_str} ({item['publish_at']}) | {item['title']}")
            if not item.get("shorts_only") and item.get("short_publish_at"):
                short_slot = item["short_publish_at"]
                short_local = (
                    short_slot
                    if short_slot in ("PUBLIC NOW", "DRAFT (private)")
                    else f"{_format_local_slot(short_slot, cfg.youtube.timezone)} ({short_slot})"
                )
                print(f"    └─ Short: {short_local}")
    else:
        print(
            f"UPLOAD COMPLETE: uploaded={summary['uploaded']} | "
            f"shorts_uploaded={summary.get('shorts_uploaded', 0)} | "
            f"failed={summary['failed']} | queued_total={summary['total_queued']}"
        )
        print(f"State file: {summary['state_file']}")
        studio_links = []
        for item in summary["items"]:
            if item.get("status") == "uploaded" and item.get("studio_editor_url"):
                label = f"{item['report_ref']} [SHORT]" if item.get("is_short") else item["report_ref"]
                studio_links.append((label, item.get("studio_editor_url")))
            short_info = item.get("short")
            if isinstance(short_info, dict) and short_info.get("status") == "uploaded" and short_info.get("studio_editor_url"):
                studio_links.append((f"{item['report_ref']} [SHORT]", short_info.get("studio_editor_url")))
        if studio_links:
            print("-" * 60)
            print("YouTube Studio Editor links (for 1-click End screen -> Import from video):")
            for ref, url in studio_links:
                print(f"  {ref}: {url}")
    print("=" * 60)

    return 1 if summary["failed"] > 0 or summary["quota_stopped"] else 0


if __name__ == "__main__":
    sys.exit(main())
