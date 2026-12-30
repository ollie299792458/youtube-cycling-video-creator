"""YouTube Data API v3 resumable uploader and queue orchestrator."""

from __future__ import annotations

import itertools
import json
import logging
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import AppConfig
from .scheduler import find_next_available_slot, format_utc_rfc3339
from .thumbnail_generator import ensure_thumbnail
from .upload_state import (
    get_occupied_publish_times,
    is_uploaded,
    load_upload_state,
    record_upload,
    save_upload_state,
)

logger = logging.getLogger(__name__)

_RETRIABLE_STATUS_CODES = {500, 502, 503, 504}
_MAX_RETRIES = 5
_CHUNK_SIZE_BYTES = 8 * 1024 * 1024  # 8 MB
_FILENAME_DATE_RE = re.compile(r"(\d{8})(?:_(\d{4,6}))?")


class QuotaExceededError(RuntimeError):
    """Raised when YouTube Data API v3 daily quota or upload limit is reached."""


@dataclass
class QueuedVideo:
    report_ref: str
    video_path: Path
    metadata_path: Path
    metadata: Dict[str, Any]
    incident_dt: datetime


def parse_incident_datetime(metadata: Dict[str, Any]) -> datetime:
    """
    Parse incident date/time from metadata for oldest-to-newest sorting.
    Falls back to YYYYMMDD[_HHMM] in video filenames, then datetime.max.
    """
    raw_date = metadata.get("incident_date")
    if isinstance(raw_date, str) and raw_date.strip():
        cleaned = raw_date.strip()
        for fmt in (
            "%d/%m/%Y %H:%M:%S",
            "%d/%m/%Y %H:%M",
            "%d/%m/%Y",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d",
        ):
            try:
                return datetime.strptime(cleaned, fmt).replace(tzinfo=timezone.utc)
            except ValueError:
                continue
        try:
            iso = cleaned[:-1] + "+00:00" if cleaned.endswith("Z") else cleaned
            dt = datetime.fromisoformat(iso)
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
        except ValueError:
            pass

    candidates: List[str] = []
    if isinstance(metadata.get("source_video"), str):
        candidates.append(Path(metadata["source_video"]).name)
    for fn in metadata.get("video_filenames") or []:
        if isinstance(fn, str):
            candidates.append(fn)

    for cand in candidates:
        m = _FILENAME_DATE_RE.search(cand)
        if m:
            date_part = m.group(1)
            time_part = m.group(2) or "0000"
            time_part = time_part.ljust(6, "0")[:6]
            try:
                return datetime.strptime(f"{date_part}{time_part}", "%Y%m%d%H%M%S").replace(
                    tzinfo=timezone.utc
                )
            except ValueError:
                continue

    return datetime.max.replace(tzinfo=timezone.utc)


def discover_upload_queue(
    output_dir: Path,
    state: Dict[str, Dict[str, Any]],
    only_ref: Optional[str] = None,
    force: bool = False,
) -> List[QueuedVideo]:
    """
    Discover rendered <ref>_completed.mp4 + <ref>_metadata.json pairs in output_dir,
    skip already-uploaded refs (unless force=True), and sort oldest to newest.
    """
    if not output_dir.exists():
        return []

    queued: List[QueuedVideo] = []
    for mp4_path in sorted(output_dir.glob("*_completed.mp4")):
        if not mp4_path.is_file():
            continue
        report_ref = mp4_path.name[: -len("_completed.mp4")]
        if only_ref and report_ref != only_ref:
            continue
        if not force and is_uploaded(state, report_ref):
            logger.debug("Skipping %s (already uploaded).", report_ref)
            continue

        meta_path = output_dir / f"{report_ref}_metadata.json"
        if not meta_path.is_file():
            logger.warning("Skipping %s: missing metadata file %s", report_ref, meta_path.name)
            continue

        try:
            metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Skipping %s: failed to parse %s (%s)", report_ref, meta_path.name, exc)
            continue

        incident_dt = parse_incident_datetime(metadata)
        queued.append(
            QueuedVideo(
                report_ref=report_ref,
                video_path=mp4_path,
                metadata_path=meta_path,
                metadata=metadata,
                incident_dt=incident_dt,
            )
        )

    queued.sort(key=lambda item: (item.incident_dt, item.report_ref))
    return queued


def format_youtube_title(
    raw_title: str,
    report_ref: str,
    incident_dt: Optional[datetime] = None,
) -> str:
    """
    Normalize, strip characters YouTube rejects (<, >), and clamp to 100 chars.
    """
    del incident_dt  # Month/year belongs in the description, not the title.
    cleaned = (raw_title or "").replace("<", "").replace(">", "").strip()
    title = cleaned or f"Cycling Incident ({report_ref})"

    if len(title) <= 100:
        return title
    return title[:97].rstrip() + "..."


def generate_plate_variations(vehicle_registration: str) -> List[str]:
    """
    Generate all unique license plate variations swapping 0 <-> O and with/without spaces.
    Returns an empty list for empty or placeholder registrations (e.g. 'UNKNOWN').
    """
    cleaned = " ".join((vehicle_registration or "").upper().split())
    if not cleaned or cleaned in {"UNKNOWN", "N/A", "NA", "NONE", "NOT KNOWN", "UNRECORDED"}:
        return []

    compact = cleaned.replace(" ", "")
    base_forms: List[str] = []
    if " " in cleaned:
        base_forms.append(cleaned)
    elif re.match(r"^[A-Z]{2}[0-9O]{2}[A-Z0-9]{3}$", compact):
        base_forms.append(f"{compact[:4]} {compact[4:]}")
    if compact not in base_forms:
        base_forms.append(compact)

    zero_o_positions = sum(1 for ch in compact if ch in {"0", "O"})
    if zero_o_positions > 6:
        def variants_per_form(form: str) -> List[str]:
            return [form, form.replace("0", "O"), form.replace("O", "0")]
    else:
        def variants_per_form(form: str) -> List[str]:
            choices = [("0", "O") if ch in {"0", "O"} else (ch,) for ch in form]
            return ["".join(combo) for combo in itertools.product(*choices)]

    ordered: List[str] = []
    seen = set()
    for form in base_forms:
        for variant in variants_per_form(form):
            if variant not in seen:
                seen.add(variant)
                ordered.append(variant)
    return ordered


def format_youtube_description(
    raw_desc: str,
    footer: str = "",
    incident_dt: Optional[datetime] = None,
    vehicle_registration: str = "",
) -> str:
    """
    Combine description with incident Month YYYY (when known and not already present),
    optional footer, and license plate variations at the end, clamped to YouTube's
    5000-char limit.
    """
    body = (raw_desc or "").strip()
    date_note = ""
    if incident_dt is not None and incident_dt.year < 9999:
        month_year = incident_dt.strftime("%B %Y")
        if not (
            re.search(rf"\b{re.escape(incident_dt.strftime('%B'))}\b", body, re.IGNORECASE)
            and re.search(rf"\b{incident_dt.year}\b", body)
        ):
            date_note = f"Recorded in {month_year}."

    plate_variants = generate_plate_variations(vehicle_registration)
    plate_note = f"Registration: {', '.join(plate_variants)}" if plate_variants else ""

    parts = [p.strip() for p in (body, date_note, footer or "", plate_note) if p and p.strip()]
    combined = "\n\n".join(parts)
    if len(combined) <= 5000:
        return combined
    return combined[:4997].rstrip() + "..."


def _http_status(exc: Exception) -> Optional[int]:
    resp = getattr(exc, "resp", None)
    if resp is not None:
        return getattr(resp, "status", None)
    return None


def _is_quota_error(exc: Exception) -> bool:
    status = _http_status(exc)
    if status != 403:
        return False
    text = f"{exc} {getattr(exc, 'content', b'')}".lower()
    return any(tok in text for tok in ("quotaexceeded", "dailylimitexceeded", "uploadlimitexceeded"))


def _is_retriable_error(exc: Exception) -> bool:
    status = _http_status(exc)
    if status in _RETRIABLE_STATUS_CODES:
        return True
    return isinstance(exc, (OSError, TimeoutError))


def _execute_resumable_insert(
    request: Any,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Run a resumable YouTube videos.insert request with exponential backoff."""
    response = None
    retry = 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status is not None:
                logger.info("Upload progress: %.1f%%", status.progress() * 100.0)
        except Exception as exc:
            if _is_quota_error(exc):
                raise QuotaExceededError(f"YouTube API quota/upload limit exceeded: {exc}") from exc
            if _is_retriable_error(exc) and retry < _MAX_RETRIES:
                retry += 1
                delay = (2 ** retry) + random.uniform(0.0, 1.0)
                logger.warning("Transient upload error (%s); retrying in %.1fs (%d/%d)...", exc, delay, retry, _MAX_RETRIES)
                sleep_fn(delay)
                continue
            raise
    return response


def upload_single_video(
    service: Any,
    item: QueuedVideo,
    cfg: AppConfig,
    publish_at_utc: Optional[str],
    thumbnail_path: Optional[Path] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    publish_now: bool = False,
) -> Tuple[str, bool]:
    """
    Upload one video (and optional thumbnail) to YouTube.
    Returns (video_id, thumbnail_uploaded).
    """
    from googleapiclient.http import MediaFileUpload

    title = format_youtube_title(
        item.metadata.get("suggested_youtube_title", ""),
        item.report_ref,
        incident_dt=item.incident_dt,
    )
    description = format_youtube_description(
        item.metadata.get("suggested_youtube_description", ""),
        cfg.youtube.description_footer,
        incident_dt=item.incident_dt,
        vehicle_registration=item.metadata.get("vehicle_registration", ""),
    )

    status_body: Dict[str, Any] = {
        "privacyStatus": "public" if publish_now else "private",
        "selfDeclaredMadeForKids": cfg.youtube.made_for_kids,
    }
    if publish_at_utc and not publish_now:
        status_body["publishAt"] = publish_at_utc

    body: Dict[str, Any] = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": list(cfg.youtube.default_tags),
            "categoryId": cfg.youtube.category_id,
        },
        "status": status_body,
    }

    media = MediaFileUpload(
        str(item.video_path),
        mimetype="video/mp4",
        chunksize=_CHUNK_SIZE_BYTES,
        resumable=True,
    )
    request = service.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
    )
    response = _execute_resumable_insert(request, sleep_fn=sleep_fn)
    video_id = response["id"]

    thumb_ok = False
    if thumbnail_path is not None and thumbnail_path.is_file():
        mime = "image/png" if thumbnail_path.suffix.lower() == ".png" else "image/jpeg"
        thumb_media = MediaFileUpload(str(thumbnail_path), mimetype=mime, resumable=False)
        try:
            service.thumbnails().set(videoId=video_id, media_body=thumb_media).execute()
            thumb_ok = True
        except Exception as exc:
            if _is_quota_error(exc):
                logger.warning("Quota exceeded when uploading thumbnail for %s (%s).", video_id, exc)
            elif _http_status(exc) == 403:
                logger.warning(
                    "Thumbnail upload forbidden for %s (channel may require phone verification): %s",
                    video_id,
                    exc,
                )
            else:
                logger.warning("Failed to upload thumbnail for %s: %s", video_id, exc)

    return video_id, thumb_ok


def upload_queued_videos(
    cfg: AppConfig,
    service: Any = None,
    only_ref: Optional[str] = None,
    explicit_publish_at: Optional[str] = None,
    start_date: Optional[str] = None,
    max_uploads: Optional[int] = None,
    draft_only: bool = False,
    publish_now: bool = False,
    upload_thumbnail: Optional[bool] = None,
    delete_mp4_after_upload: bool = False,
    force: bool = False,
    dry_run: bool = False,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Plan and/or execute YouTube uploads for queued videos in cfg.output_dir.
    Updates cfg.youtube.state_file atomically after each upload.
    """
    state = load_upload_state(cfg.youtube.state_file)
    queue = discover_upload_queue(
        output_dir=cfg.output_dir,
        state=state,
        only_ref=only_ref,
        force=force,
    )

    limit = cfg.youtube.max_uploads_per_run if max_uploads is None else max(0, max_uploads)
    if only_ref and max_uploads is None:
        limit = 1
    selected = queue[:limit]

    if explicit_publish_at and len(selected) > 1:
        raise ValueError(
            "--publish-at can only be used when uploading a single video "
            "(specify a report_ref or --max-uploads 1)."
        )

    use_thumbnails = cfg.youtube.upload_thumbnail if upload_thumbnail is None else upload_thumbnail
    occupied = get_occupied_publish_times(state)

    results: List[Dict[str, Any]] = []
    uploaded_count = 0
    failed_count = 0
    quota_stopped = False

    for item in selected:
        if publish_now:
            publish_at_utc = None
        elif draft_only:
            publish_at_utc = None
        elif explicit_publish_at:
            from .scheduler import parse_utc_timestamp
            publish_at_utc = format_utc_rfc3339(parse_utc_timestamp(explicit_publish_at))
        else:
            slot_dt = find_next_available_slot(
                timezone_name=cfg.youtube.timezone,
                schedule_days=cfg.youtube.schedule_days,
                publish_time=cfg.youtube.publish_time,
                min_lead_hours=cfg.youtube.min_lead_hours,
                occupied_slots=occupied,
                start_date=start_date,
                now=now,
                interval_days=cfg.youtube.publish_interval_days,
            )
            publish_at_utc = format_utc_rfc3339(slot_dt)

        title = format_youtube_title(
            item.metadata.get("suggested_youtube_title", ""),
            item.report_ref,
            incident_dt=item.incident_dt,
        )

        if dry_run:
            if publish_at_utc:
                occupied.append(publish_at_utc)
            results.append({
                "report_ref": item.report_ref,
                "title": title,
                "incident_date": item.metadata.get("incident_date"),
                "publish_at": publish_at_utc or "DRAFT (private)",
                "video_path": str(item.video_path),
                "status": "planned",
            })
            continue

        thumb_path: Optional[Path] = None
        if use_thumbnails:
            seek = max(0.0, cfg.video.teaser_before_seconds + cfg.youtube.thumbnail_offset_seconds)
            raw_thumb_ts = item.metadata.get("thumbnail_timestamp")
            raw_inc_ts = item.metadata.get("incident_timestamp")
            if raw_thumb_ts is not None and raw_inc_ts is not None:
                thumb_ts_f = float(raw_thumb_ts)
                inc_ts_f = float(raw_inc_ts)
                raw_t_start = item.metadata.get("teaser_start")
                raw_t_end = item.metadata.get("teaser_end")
                if raw_t_start is not None and raw_t_end is not None and float(raw_t_end) > float(raw_t_start):
                    teaser_start = float(raw_t_start)
                    teaser_end = float(raw_t_end)
                else:
                    teaser_start = max(0.0, inc_ts_f - cfg.video.teaser_before_seconds)
                    teaser_end = inc_ts_f + cfg.video.teaser_after_seconds
                if teaser_start <= thumb_ts_f <= teaser_end:
                    seek = max(0.0, thumb_ts_f - teaser_start + cfg.youtube.thumbnail_offset_seconds)
                else:
                    teaser_dur = teaser_end - teaser_start
                    num_screens = len(item.metadata.get("explanation_screens") or [])
                    slow_mo_dur = (
                        (cfg.video.slow_mo_before_seconds + cfg.video.slow_mo_after_seconds)
                        / max(0.1, min(1.0, cfg.video.slow_mo_speed))
                        if cfg.video.slow_mo_enabled
                        else 0.0
                    )
                    full_clip_offset = teaser_dur + num_screens * cfg.video.screen_duration_seconds + slow_mo_dur
                    seek = max(0.0, full_clip_offset + thumb_ts_f + cfg.youtube.thumbnail_offset_seconds)
            try:
                thumb_path = ensure_thumbnail(
                    output_dir=cfg.output_dir,
                    report_ref=item.report_ref,
                    completed_video=item.video_path,
                    seek_seconds=seek,
                )
            except Exception as exc:
                logger.warning("Thumbnail generation failed for %s (%s); continuing without thumbnail.", item.report_ref, exc)

        previous_video_id = (
            state.get(item.report_ref, {}).get("video_id")
            if force and isinstance(state.get(item.report_ref), dict)
            else None
        )
        try:
            logger.info(
                "Uploading %s (%s) -> %s",
                item.report_ref,
                title,
                "PUBLIC NOW" if publish_now else (publish_at_utc or "DRAFT"),
            )
            video_id, thumb_ok = upload_single_video(
                service=service,
                item=item,
                cfg=cfg,
                publish_at_utc=publish_at_utc,
                thumbnail_path=thumb_path,
                publish_now=publish_now,
            )
            entry = record_upload(
                state=state,
                report_ref=item.report_ref,
                video_id=video_id,
                title=title,
                publish_at=publish_at_utc,
                thumbnail_uploaded=thumb_ok,
                end_screen_applied=False,
                seeded=False,
            )
            save_upload_state(cfg.youtube.state_file, state)
            if publish_at_utc:
                occupied.append(publish_at_utc)

            if previous_video_id and previous_video_id != video_id:
                try:
                    service.videos().delete(id=previous_video_id).execute()
                    logger.info(
                        "Deleted superseded YouTube video %s for %s.",
                        previous_video_id,
                        item.report_ref,
                    )
                except Exception as exc:
                    logger.warning(
                        "Could not delete superseded YouTube video %s for %s (%s). "
                        "Delete it manually in YouTube Studio or re-auth with --auth-only.",
                        previous_video_id,
                        item.report_ref,
                        exc,
                    )

            # Mirror YouTube metadata into <ref>_metadata.json
            item.metadata["youtube"] = {
                "video_id": video_id,
                "publish_at": entry["publish_at"],
                "uploaded_at": entry["uploaded_at"],
                "youtube_url": entry["youtube_url"],
                "studio_editor_url": entry["studio_editor_url"],
                "thumbnail_uploaded": thumb_ok,
                "end_screen_applied": False,
            }
            item.metadata_path.write_text(json.dumps(item.metadata, indent=2), encoding="utf-8")

            if delete_mp4_after_upload and item.video_path.is_file():
                item.video_path.unlink()
                logger.info("Deleted rendered MP4 after upload: %s", item.video_path)

            uploaded_count += 1
            results.append(entry)
        except QuotaExceededError as exc:
            logger.error("Stopping batch: %s", exc)
            quota_stopped = True
            break
        except Exception as exc:
            logger.exception("Failed uploading %s: %s", item.report_ref, exc)
            failed_count += 1
            results.append({
                "report_ref": item.report_ref,
                "status": "failed",
                "error": str(exc),
            })

    return {
        "total_queued": len(queue),
        "selected": len(selected),
        "uploaded": uploaded_count,
        "failed": failed_count,
        "quota_stopped": quota_stopped,
        "dry_run": dry_run,
        "state_file": str(cfg.youtube.state_file),
        "items": results,
    }
