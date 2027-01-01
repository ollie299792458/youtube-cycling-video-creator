"""YouTube Data API v3 resumable uploader and queue orchestrator."""

from __future__ import annotations

import itertools
import json
import logging
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from .config import AppConfig
from .scheduler import find_next_available_slot, format_utc_rfc3339, parse_utc_timestamp
from .thumbnail_generator import ensure_thumbnail
from .upload_state import (
    get_occupied_publish_times,
    is_short_uploaded,
    is_uploaded,
    load_upload_state,
    record_short_upload,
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
    short_video_path: Optional[Path] = None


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
    shorts_only: bool = False,
) -> List[QueuedVideo]:
    """
    Discover rendered <ref>_completed.mp4 (or <ref>_short.mp4 when shorts_only=True)
    + <ref>_metadata.json pairs in output_dir, skip already-uploaded refs (unless
    force=True), and sort oldest to newest.
    """
    if not output_dir.exists():
        return []

    queued: List[QueuedVideo] = []
    if shorts_only:
        candidates = sorted(output_dir.glob("*_short.mp4"))
        suffix = "_short.mp4"
    else:
        candidates = sorted(output_dir.glob("*_completed.mp4"))
        suffix = "_completed.mp4"

    for mp4_path in candidates:
        if not mp4_path.is_file():
            continue
        report_ref = mp4_path.name[: -len(suffix)]
        if only_ref and report_ref != only_ref:
            continue
        if shorts_only:
            if not force and is_short_uploaded(state, report_ref):
                logger.debug("Skipping %s Short (already uploaded).", report_ref)
                continue
        elif not force and is_uploaded(state, report_ref):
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

        short_path = mp4_path if shorts_only else (output_dir / f"{report_ref}_short.mp4")
        resolved_short = short_path if short_path.is_file() else None
        regular_path = (output_dir / f"{report_ref}_completed.mp4") if shorts_only else mp4_path
        resolved_video = regular_path if regular_path.is_file() else mp4_path

        incident_dt = parse_incident_datetime(metadata)
        queued.append(
            QueuedVideo(
                report_ref=report_ref,
                video_path=resolved_video,
                metadata_path=meta_path,
                metadata=metadata,
                incident_dt=incident_dt,
                short_video_path=resolved_short,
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


_MONTH_YEAR_RE = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}\b",
    re.IGNORECASE,
)


def _has_month_year(text: str) -> bool:
    """Return True if text already contains a 'Month YYYY' date string."""
    return bool(_MONTH_YEAR_RE.search(text or ""))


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
    if incident_dt is not None and incident_dt.year < 9999 and not _has_month_year(body):
        date_note = f"Recorded in {incident_dt.strftime('%B %Y')}."

    plate_variants = generate_plate_variations(vehicle_registration)
    plate_note = f"Registration: {', '.join(plate_variants)}" if plate_variants else ""

    parts = [p.strip() for p in (body, date_note, footer or "", plate_note) if p and p.strip()]
    combined = "\n\n".join(parts)
    if len(combined) <= 5000:
        return combined
    return combined[:4997].rstrip() + "..."


def compute_short_publish_at(
    regular_publish_at_utc: Optional[str],
    timezone_name: str,
    offset_days: int = 1,
) -> Optional[str]:
    """
    Schedule a Short offset_days calendar days after regular_publish_at_utc while
    preserving the local wall-clock time (e.g. 18:00 across DST transitions).
    """
    if not regular_publish_at_utc:
        return None
    tz = ZoneInfo(timezone_name)
    local_dt = parse_utc_timestamp(regular_publish_at_utc).astimezone(tz)
    target_date = local_dt.date() + timedelta(days=int(offset_days))
    target_local = datetime.combine(
        target_date,
        local_dt.time().replace(tzinfo=None),
        tzinfo=tz,
    )
    return format_utc_rfc3339(target_local.astimezone(timezone.utc))


def format_short_description(
    raw_desc: str,
    footer: str = "",
    incident_dt: Optional[datetime] = None,
    vehicle_registration: str = "",
    regular_video_id: Optional[str] = None,
    hashtags: Optional[List[str]] = None,
) -> str:
    """
    Build a YouTube Short description linking back to the full regular video
    (when known) and appending Short hashtags, clamped to YouTube's 5000-char limit.
    """
    body = (raw_desc or "").strip()
    date_note = ""
    if incident_dt is not None and incident_dt.year < 9999 and not _has_month_year(body):
        date_note = f"Recorded in {incident_dt.strftime('%B %Y')}."

    full_link = f"Full video: https://youtu.be/{regular_video_id}" if regular_video_id else ""
    plate_variants = generate_plate_variations(vehicle_registration)
    plate_note = f"Registration: {', '.join(plate_variants)}" if plate_variants else ""

    normalized_tags: List[str] = []
    seen = set()
    for tag in hashtags or []:
        t = tag.strip()
        if not t:
            continue
        if not t.startswith("#"):
            t = f"#{t}"
        key = t.lower()
        if key not in seen and key not in body.lower():
            seen.add(key)
            normalized_tags.append(t)
    hashtag_line = " ".join(normalized_tags)

    parts = [
        p.strip()
        for p in (body, full_link, date_note, footer or "", plate_note, hashtag_line)
        if p and p.strip()
    ]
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
    video_path_override: Optional[Path] = None,
    description_override: Optional[str] = None,
    tags_override: Optional[List[str]] = None,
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
    description = (
        description_override
        if description_override is not None
        else format_youtube_description(
            item.metadata.get("suggested_youtube_description", ""),
            cfg.youtube.description_footer,
            incident_dt=item.incident_dt,
            vehicle_registration=item.metadata.get("vehicle_registration", ""),
        )
    )
    tags = list(tags_override) if tags_override is not None else list(cfg.youtube.default_tags)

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
            "tags": tags,
            "categoryId": cfg.youtube.category_id,
        },
        "status": status_body,
    }

    target_video = video_path_override if video_path_override is not None else item.video_path
    media = MediaFileUpload(
        str(target_video),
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
    upload_shorts: Optional[bool] = None,
    shorts_only: bool = False,
    delete_mp4_after_upload: bool = False,
    force: bool = False,
    dry_run: bool = False,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Plan and/or execute YouTube uploads for queued videos (and companion Shorts)
    in cfg.output_dir. Updates cfg.youtube.state_file atomically after each upload.
    """
    state = load_upload_state(cfg.youtube.state_file)
    queue = discover_upload_queue(
        output_dir=cfg.output_dir,
        state=state,
        only_ref=only_ref,
        force=force,
        shorts_only=shorts_only,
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
    use_shorts = True if shorts_only else (cfg.shorts.enabled if upload_shorts is None else upload_shorts)
    occupied = get_occupied_publish_times(state)
    current_now = now or datetime.now(timezone.utc)
    if current_now.tzinfo is None:
        current_now = current_now.replace(tzinfo=timezone.utc)

    def _compute_short_slot(
        regular_slot_utc: Optional[str],
        existing_regular_entry: Optional[Dict[str, Any]],
    ) -> Optional[str]:
        if publish_now or draft_only:
            return None
        if shorts_only and explicit_publish_at:
            return format_utc_rfc3339(parse_utc_timestamp(explicit_publish_at))
        base_slot = regular_slot_utc or (
            existing_regular_entry.get("publish_at") if existing_regular_entry else None
        )
        if base_slot:
            candidate = compute_short_publish_at(
                base_slot,
                cfg.youtube.timezone,
                cfg.shorts.publish_offset_days,
            )
            min_allowed = current_now + timedelta(hours=cfg.youtube.min_lead_hours)
            if candidate and (not shorts_only or parse_utc_timestamp(candidate) >= min_allowed):
                return candidate
        fallback_dt = find_next_available_slot(
            timezone_name=cfg.youtube.timezone,
            schedule_days=cfg.youtube.schedule_days,
            publish_time=cfg.youtube.publish_time,
            min_lead_hours=cfg.youtube.min_lead_hours,
            occupied_slots=occupied,
            start_date=start_date,
            now=now,
            interval_days=cfg.youtube.publish_interval_days,
        )
        return format_utc_rfc3339(fallback_dt)

    results: List[Dict[str, Any]] = []
    uploaded_count = 0
    shorts_uploaded_count = 0
    failed_count = 0
    quota_stopped = False

    for item in selected:
        title = format_youtube_title(
            item.metadata.get("suggested_youtube_title", ""),
            item.report_ref,
            incident_dt=item.incident_dt,
        )
        should_upload_short = (
            use_shorts
            and item.short_video_path is not None
            and item.short_video_path.is_file()
            and (force or not is_short_uploaded(state, item.report_ref))
        )

        publish_at_utc: Optional[str] = None
        if not shorts_only:
            if publish_now or draft_only:
                publish_at_utc = None
            elif explicit_publish_at:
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

        existing_entry = state.get(item.report_ref) if isinstance(state.get(item.report_ref), dict) else None
        short_publish_at_utc = (
            _compute_short_slot(publish_at_utc, existing_entry) if should_upload_short else None
        )

        if dry_run:
            if not shorts_only and publish_at_utc:
                occupied.append(publish_at_utc)
            if shorts_only and short_publish_at_utc:
                occupied.append(short_publish_at_utc)
            planned: Dict[str, Any] = {
                "report_ref": item.report_ref,
                "title": title,
                "incident_date": item.metadata.get("incident_date"),
                "publish_at": (
                    (short_publish_at_utc or "DRAFT (private)")
                    if shorts_only
                    else (publish_at_utc or "DRAFT (private)")
                ),
                "video_path": str(item.short_video_path if shorts_only else item.video_path),
                "status": "planned",
                "shorts_only": shorts_only,
            }
            if should_upload_short:
                planned["short_publish_at"] = short_publish_at_utc or (
                    "PUBLIC NOW" if publish_now else "DRAFT (private)"
                )
                planned["short_video_path"] = str(item.short_video_path)
            results.append(planned)
            continue

        regular_entry: Optional[Dict[str, Any]] = existing_entry
        if not shorts_only:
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
                regular_entry = entry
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
                continue

        if should_upload_short and item.short_video_path is not None:
            regular_video_id = regular_entry.get("video_id") if isinstance(regular_entry, dict) else None
            short_desc = format_short_description(
                raw_desc=item.metadata.get("suggested_youtube_description", ""),
                footer=cfg.youtube.description_footer,
                incident_dt=item.incident_dt,
                vehicle_registration=item.metadata.get("vehicle_registration", ""),
                regular_video_id=regular_video_id,
                hashtags=cfg.shorts.hashtags,
            )
            short_tags = list(cfg.youtube.default_tags)
            if not any(t.lower() == "shorts" for t in short_tags):
                short_tags.append("shorts")

            short_thumb_path: Optional[Path] = None
            if use_thumbnails and cfg.shorts.upload_thumbnail:
                cand_thumb = cfg.output_dir / f"{item.report_ref}_thumbnail.jpg"
                if cand_thumb.is_file():
                    short_thumb_path = cand_thumb

            existing_short = (
                state.get(item.report_ref, {}).get("short")
                if force and isinstance(state.get(item.report_ref), dict)
                else None
            )
            previous_short_id = existing_short.get("video_id") if isinstance(existing_short, dict) else None

            try:
                logger.info(
                    "Uploading Short %s (%s) -> %s",
                    item.report_ref,
                    title,
                    "PUBLIC NOW" if publish_now else (short_publish_at_utc or "DRAFT"),
                )
                short_id, short_thumb_ok = upload_single_video(
                    service=service,
                    item=item,
                    cfg=cfg,
                    publish_at_utc=short_publish_at_utc,
                    thumbnail_path=short_thumb_path,
                    publish_now=publish_now,
                    video_path_override=item.short_video_path,
                    description_override=short_desc,
                    tags_override=short_tags,
                )
                short_entry = record_short_upload(
                    state=state,
                    report_ref=item.report_ref,
                    video_id=short_id,
                    title=title,
                    publish_at=short_publish_at_utc,
                    thumbnail_uploaded=short_thumb_ok,
                )
                save_upload_state(cfg.youtube.state_file, state)
                if shorts_only and short_publish_at_utc:
                    occupied.append(short_publish_at_utc)

                if previous_short_id and previous_short_id != short_id:
                    try:
                        service.videos().delete(id=previous_short_id).execute()
                        logger.info(
                            "Deleted superseded YouTube Short %s for %s.",
                            previous_short_id,
                            item.report_ref,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Could not delete superseded YouTube Short %s for %s (%s).",
                            previous_short_id,
                            item.report_ref,
                            exc,
                        )

                item.metadata["youtube_short"] = {
                    "video_id": short_id,
                    "publish_at": short_entry["publish_at"],
                    "uploaded_at": short_entry["uploaded_at"],
                    "youtube_url": short_entry["youtube_url"],
                    "studio_editor_url": short_entry["studio_editor_url"],
                    "thumbnail_uploaded": short_thumb_ok,
                }
                item.metadata_path.write_text(json.dumps(item.metadata, indent=2), encoding="utf-8")

                if delete_mp4_after_upload and item.short_video_path.is_file():
                    item.short_video_path.unlink()
                    logger.info("Deleted rendered Short MP4 after upload: %s", item.short_video_path)

                shorts_uploaded_count += 1
                if shorts_only:
                    uploaded_count += 1
                    results.append({**short_entry, "report_ref": item.report_ref, "is_short": True})
                elif isinstance(regular_entry, dict):
                    regular_entry["short"] = short_entry
            except QuotaExceededError as exc:
                logger.error("Stopping batch: %s", exc)
                quota_stopped = True
                break
            except Exception as exc:
                logger.exception("Failed uploading Short for %s: %s", item.report_ref, exc)
                failed_count += 1
                results.append({
                    "report_ref": item.report_ref,
                    "is_short": True,
                    "status": "failed",
                    "error": str(exc),
                })

    return {
        "total_queued": len(queue),
        "selected": len(selected),
        "uploaded": uploaded_count,
        "shorts_uploaded": shorts_uploaded_count,
        "failed": failed_count,
        "quota_stopped": quota_stopped,
        "dry_run": dry_run,
        "state_file": str(cfg.youtube.state_file),
        "items": results,
    }


def update_uploaded_metadata(
    cfg: AppConfig,
    service: Any = None,
    only_ref: Optional[str] = None,
    include_regular: bool = True,
    include_shorts: bool = True,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Update title, description, and tags of already-uploaded regular videos and/or
    YouTube Shorts in-place via videos.list + videos.update (50 quota units per
    changed video; unchanged snippets are skipped).
    """
    state = load_upload_state(cfg.youtube.state_file)
    if only_ref:
        target_refs = [only_ref] if only_ref in state else []
    else:
        target_refs = sorted(
            ref for ref in state if (cfg.output_dir / f"{ref}_metadata.json").is_file()
        )

    results: List[Dict[str, Any]] = []
    updated_count = 0
    unchanged_count = 0
    failed_count = 0
    not_found_count = 0
    quota_stopped = False

    def _apply_snippet_update(
        ref: str,
        entry_dict: Dict[str, Any],
        video_id: str,
        is_short: bool,
        target_title: str,
        target_desc: str,
        target_tags: List[str],
    ) -> bool:
        nonlocal updated_count, unchanged_count, failed_count, not_found_count, quota_stopped
        if dry_run:
            results.append({
                "report_ref": ref,
                "video_id": video_id,
                "is_short": is_short,
                "title": target_title,
                "status": "dry_run",
            })
            return True

        try:
            resp = service.videos().list(part="snippet", id=video_id).execute()
            items = resp.get("items") or []
            if not items:
                not_found_count += 1
                results.append({
                    "report_ref": ref,
                    "video_id": video_id,
                    "is_short": is_short,
                    "title": target_title,
                    "status": "not_found",
                })
                return True

            snippet = dict(items[0].get("snippet") or {})
            current_tags = list(snippet.get("tags") or [])
            if (
                snippet.get("title") == target_title
                and snippet.get("description") == target_desc
                and current_tags == target_tags
            ):
                unchanged_count += 1
                results.append({
                    "report_ref": ref,
                    "video_id": video_id,
                    "is_short": is_short,
                    "title": target_title,
                    "status": "unchanged",
                })
                return True

            snippet["title"] = target_title
            snippet["description"] = target_desc
            snippet["tags"] = target_tags
            service.videos().update(
                part="snippet",
                body={"id": video_id, "snippet": snippet},
            ).execute()

            entry_dict["title"] = target_title
            save_upload_state(cfg.youtube.state_file, state)
            updated_count += 1
            results.append({
                "report_ref": ref,
                "video_id": video_id,
                "is_short": is_short,
                "title": target_title,
                "status": "updated",
            })
            return True
        except Exception as exc:
            if _is_quota_error(exc):
                logger.error("Stopping metadata updates due to quota error: %s", exc)
                quota_stopped = True
                return False
            logger.exception(
                "Failed updating metadata for %s (%s, short=%s): %s",
                ref,
                video_id,
                is_short,
                exc,
            )
            failed_count += 1
            results.append({
                "report_ref": ref,
                "video_id": video_id,
                "is_short": is_short,
                "title": target_title,
                "status": "failed",
                "error": str(exc),
            })
            return True

    for ref in target_refs:
        if quota_stopped:
            break
        entry = state.get(ref)
        if not isinstance(entry, dict):
            continue
        meta_path = cfg.output_dir / f"{ref}_metadata.json"
        if not meta_path.is_file():
            logger.warning("Skipping %s: missing metadata file %s", ref, meta_path.name)
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Skipping %s: failed to parse %s (%s)", ref, meta_path.name, exc)
            failed_count += 1
            results.append({
                "report_ref": ref,
                "is_short": False,
                "status": "failed",
                "error": str(exc),
            })
            continue

        incident_dt = parse_incident_datetime(meta)
        target_title = format_youtube_title(
            meta.get("suggested_youtube_title", ""),
            ref,
            incident_dt=incident_dt,
        )
        regular_video_id = entry.get("video_id")

        if include_regular and regular_video_id:
            reg_desc = format_youtube_description(
                meta.get("suggested_youtube_description", ""),
                cfg.youtube.description_footer,
                incident_dt=incident_dt,
                vehicle_registration=meta.get("vehicle_registration", ""),
            )
            reg_tags = list(cfg.youtube.default_tags)
            if not _apply_snippet_update(
                ref=ref,
                entry_dict=entry,
                video_id=regular_video_id,
                is_short=False,
                target_title=target_title,
                target_desc=reg_desc,
                target_tags=reg_tags,
            ):
                break

        short_entry = entry.get("short")
        short_video_id = short_entry.get("video_id") if isinstance(short_entry, dict) else None
        if include_shorts and short_video_id and not quota_stopped:
            short_desc = format_short_description(
                raw_desc=meta.get("suggested_youtube_description", ""),
                footer=cfg.youtube.description_footer,
                incident_dt=incident_dt,
                vehicle_registration=meta.get("vehicle_registration", ""),
                regular_video_id=regular_video_id,
                hashtags=cfg.shorts.hashtags,
            )
            short_tags = list(cfg.youtube.default_tags)
            if not any(t.lower() == "shorts" for t in short_tags):
                short_tags.append("shorts")
            if not _apply_snippet_update(
                ref=ref,
                entry_dict=short_entry,
                video_id=short_video_id,
                is_short=True,
                target_title=target_title,
                target_desc=short_desc,
                target_tags=short_tags,
            ):
                break

    return {
        "updated": updated_count,
        "unchanged": unchanged_count,
        "failed": failed_count,
        "not_found": not_found_count,
        "quota_stopped": quota_stopped,
        "dry_run": dry_run,
        "state_file": str(cfg.youtube.state_file),
        "items": results,
    }
