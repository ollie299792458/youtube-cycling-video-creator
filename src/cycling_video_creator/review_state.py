"""Persistent review state backup with atomic writes (e.g. for cloud-synced storage)."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from .models import IncidentReportData


def atomic_write_json(target_path: Path, payload_obj: Any, sort_keys: bool = False) -> None:
    """Atomically write JSON so cloud sync (e.g. Google Drive, Dropbox, OneDrive) never sees a partial file."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(payload_obj, indent=2, sort_keys=sort_keys) + "\n"

    fd, tmp_path_str = tempfile.mkstemp(
        dir=str(target_path.parent),
        prefix=f".{target_path.stem}_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_path_str)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target_path)
    except BaseException:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def load_review_state(state_file: Path) -> Dict[str, Dict[str, Any]]:
    """Load the review state JSON dictionary from disk (returns {} if missing)."""
    if not state_file.exists():
        return {}
    raw = state_file.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in review state file: {state_file}")
    return data


def save_review_state(state_file: Path, state: Dict[str, Dict[str, Any]]) -> None:
    """Atomically write review state JSON."""
    atomic_write_json(state_file, state, sort_keys=True)


def build_review_record(
    meta_dict: Dict[str, Any],
    updated_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a compact backup record for video_review_state.json from a metadata dict."""
    now_iso = updated_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    source_video = meta_dict.get("source_video")
    source_video_name = Path(source_video).name if isinstance(source_video, str) and source_video else None

    return {
        "report_reference": meta_dict.get("report_reference", ""),
        "source_type": meta_dict.get("source_type", "inferred_video"),
        "review_status": meta_dict.get("review_status", "needs_review"),
        "source_video": source_video,
        "source_video_name": source_video_name,
        "incident_date": meta_dict.get("incident_date"),
        "location": meta_dict.get("location"),
        "vehicle_registration": meta_dict.get("vehicle_registration"),
        "vehicle_details": meta_dict.get("vehicle_details"),
        "video_filenames": meta_dict.get("video_filenames", []),
        "incident_timestamp": meta_dict.get("incident_timestamp"),
        "incident_timestamp_seconds": meta_dict.get("incident_timestamp_seconds"),
        "thumbnail_timestamp": meta_dict.get("thumbnail_timestamp"),
        "explanation_screens": meta_dict.get("explanation_screens", []),
        "suggested_youtube_title": meta_dict.get("suggested_youtube_title", ""),
        "suggested_youtube_description": meta_dict.get("suggested_youtube_description", ""),
        "inference": meta_dict.get("inference"),
        "updated_at": now_iso,
    }


def upsert_review_record(
    state_file: Path,
    clip_id: str,
    meta_dict: Dict[str, Any],
) -> Dict[str, Any]:
    """Insert or update a clip's review record in state_file and persist atomically."""
    state = load_review_state(state_file)
    record = build_review_record(meta_dict)
    state[clip_id] = record
    save_review_state(state_file, state)
    return record


def is_clip_skipped(state: Dict[str, Dict[str, Any]], clip_id: str) -> bool:
    """Return True if clip_id was marked skipped in the review state."""
    entry = state.get(clip_id)
    return isinstance(entry, dict) and entry.get("review_status") == "skipped"


def restore_missing_metadata_from_review_state(
    state: Dict[str, Dict[str, Any]],
    output_dir: Path,
    videos_dir: Optional[Path] = None,
) -> int:
    """
    Restore <clip_id>_metadata.json files into output_dir from backed-up review state
    when missing locally (e.g., if output_dir was cleared or moved to a new machine).
    Returns the number of metadata files restored.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    restored = 0

    for clip_id, record in state.items():
        if not isinstance(record, dict):
            continue
        meta_path = output_dir / f"{clip_id}_metadata.json"
        if meta_path.exists():
            continue

        # Resolve source_video path if it moved or only filename is available
        resolved_source = record.get("source_video")
        if resolved_source and not Path(resolved_source).is_file() and videos_dir and videos_dir.is_dir():
            from .video_finder import find_video_file

            candidate_name = record.get("source_video_name") or Path(resolved_source).name
            found = find_video_file(videos_dir, candidate_name)
            if found is not None:
                resolved_source = str(found)

        report = IncidentReportData.model_validate({
            "report_reference": record.get("report_reference") or clip_id,
            "incident_date": record.get("incident_date"),
            "location": record.get("location"),
            "vehicle_registration": record.get("vehicle_registration"),
            "vehicle_details": record.get("vehicle_details"),
            "video_filenames": record.get("video_filenames") or [],
            "incident_timestamp_seconds": record.get("incident_timestamp_seconds"),
            "explanation_screens": record.get("explanation_screens") or [],
            "suggested_youtube_title": record.get("suggested_youtube_title") or "",
            "suggested_youtube_description": record.get("suggested_youtube_description") or "",
            "source_type": record.get("source_type") or "inferred_video",
            "review_status": record.get("review_status") or "needs_review",
            "inference": record.get("inference"),
        })
        meta_dict = report.to_dict()
        meta_dict["source_video"] = resolved_source
        meta_dict["source_pdf"] = None
        meta_dict["incident_timestamp"] = record.get("incident_timestamp")
        if record.get("thumbnail_timestamp") is not None:
            meta_dict["thumbnail_timestamp"] = record.get("thumbnail_timestamp")

        atomic_write_json(meta_path, meta_dict)
        restored += 1

    return restored
