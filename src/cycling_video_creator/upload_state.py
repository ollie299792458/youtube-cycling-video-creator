"""Persistent upload state management with atomic writes for cloud-synced storage."""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


def _normalize_utc_iso(ts: str) -> str:
    """Normalize an ISO-8601 / RFC-3339 timestamp string to UTC 'YYYY-MM-DDTHH:MM:SSZ'."""
    cleaned = ts.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_upload_state(state_file: Path) -> Dict[str, Dict[str, Any]]:
    """Load the upload state JSON dictionary from disk (returns {} if missing)."""
    if not state_file.exists():
        return {}
    raw = state_file.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in upload state file: {state_file}")
    return data


def save_upload_state(state_file: Path, state: Dict[str, Dict[str, Any]]) -> None:
    """Atomically write upload state JSON so cloud sync (e.g. Google Drive, Dropbox, OneDrive) never sees a partial file."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(state, indent=2, sort_keys=True) + "\n"

    fd, tmp_path_str = tempfile.mkstemp(
        dir=str(state_file.parent),
        prefix=".upload_state_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_path_str)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, state_file)
    except BaseException:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def is_uploaded(state: Dict[str, Dict[str, Any]], report_ref: str) -> bool:
    """Return True if report_ref has already been uploaded."""
    entry = state.get(report_ref)
    return isinstance(entry, dict) and entry.get("status") == "uploaded"


def is_short_uploaded(state: Dict[str, Dict[str, Any]], report_ref: str) -> bool:
    """Return True if the YouTube Short for report_ref has already been uploaded."""
    entry = state.get(report_ref)
    if not isinstance(entry, dict):
        return False
    short_entry = entry.get("short")
    return isinstance(short_entry, dict) and short_entry.get("status") == "uploaded"


def get_occupied_publish_times(state: Dict[str, Dict[str, Any]]) -> List[str]:
    """Return all recorded non-empty publish_at timestamps from the upload state."""
    slots: List[str] = []
    for entry in state.values():
        if not isinstance(entry, dict):
            continue
        publish_at = entry.get("publish_at")
        if isinstance(publish_at, str) and publish_at.strip():
            slots.append(publish_at.strip())
    return slots


def build_studio_editor_url(video_id: Optional[str]) -> Optional[str]:
    """Return the YouTube Studio editor URL for a video ID, or None if unknown."""
    if not video_id:
        return None
    return f"https://studio.youtube.com/video/{video_id}/editor"


def record_upload(
    state: Dict[str, Dict[str, Any]],
    report_ref: str,
    video_id: Optional[str],
    title: str,
    publish_at: Optional[str],
    thumbnail_uploaded: bool = False,
    end_screen_applied: bool = False,
    seeded: bool = False,
    uploaded_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Insert or update an upload record in the in-memory state dict and return it."""
    now_iso = uploaded_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    normalized_publish = _normalize_utc_iso(publish_at) if publish_at else None

    entry: Dict[str, Any] = {
        "report_ref": report_ref,
        "video_id": video_id,
        "title": title,
        "publish_at": normalized_publish,
        "uploaded_at": _normalize_utc_iso(now_iso),
        "youtube_url": f"https://youtu.be/{video_id}" if video_id else None,
        "studio_editor_url": build_studio_editor_url(video_id),
        "status": "uploaded",
        "thumbnail_uploaded": thumbnail_uploaded,
        "end_screen_applied": end_screen_applied,
        "seeded": seeded,
    }
    existing = state.get(report_ref)
    if isinstance(existing, dict) and isinstance(existing.get("short"), dict):
        entry["short"] = existing["short"]
    state[report_ref] = entry
    return entry


def record_short_upload(
    state: Dict[str, Dict[str, Any]],
    report_ref: str,
    video_id: Optional[str],
    title: str,
    publish_at: Optional[str],
    thumbnail_uploaded: bool = False,
    uploaded_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Insert or update the nested YouTube Short record under state[report_ref]['short']."""
    now_iso = uploaded_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    normalized_publish = _normalize_utc_iso(publish_at) if publish_at else None

    short_entry: Dict[str, Any] = {
        "video_id": video_id,
        "title": title,
        "publish_at": normalized_publish,
        "uploaded_at": _normalize_utc_iso(now_iso),
        "youtube_url": f"https://youtube.com/shorts/{video_id}" if video_id else None,
        "studio_editor_url": build_studio_editor_url(video_id),
        "status": "uploaded",
        "thumbnail_uploaded": thumbnail_uploaded,
    }
    parent = state.get(report_ref)
    if not isinstance(parent, dict):
        parent = {"report_ref": report_ref}
        state[report_ref] = parent
    parent["short"] = short_entry
    return short_entry


def seed_upload(
    state_file: Path,
    report_ref: str,
    published_at: str,
    video_id: Optional[str] = None,
    title: str = "",
    thumbnail_uploaded: bool = True,
    end_screen_applied: bool = True,
) -> Dict[str, Any]:
    """Seed an existing/manual upload into state_file and persist atomically."""
    state = load_upload_state(state_file)
    entry = record_upload(
        state=state,
        report_ref=report_ref,
        video_id=video_id,
        title=title,
        publish_at=published_at,
        thumbnail_uploaded=thumbnail_uploaded,
        end_screen_applied=end_screen_applied,
        seeded=True,
        uploaded_at=published_at,
    )
    save_upload_state(state_file, state)
    return entry
