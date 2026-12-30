"""Local HTTP server for reviewing, editing, and rendering unreported cycling clips."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import logging
import mimetypes
import re
import subprocess
import sys
import threading
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

from .cli import render_video_pipeline, save_metadata_files
from .config import AppConfig, load_config
from .models import ExplanationScreen, IncidentReportData, VideoInferenceMeta
from .review_state import (
    load_review_state,
    restore_missing_metadata_from_review_state,
)
from .upload_state import is_uploaded, load_upload_state
from .video_analyzer import generate_copy_from_notes, read_plate_at_timestamp
from .video_editor import VideoProperties, probe_video
from .video_finder import SUPPORTED_VIDEO_EXTENSIONS, find_video_file

logger = logging.getLogger("cycling_video.review")

_CLIP_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_DEFAULT_WEB_DIST = Path(__file__).resolve().parents[2] / "web" / "dist"


def _probe_codec_and_props(video_path: Path) -> tuple[str, VideoProperties]:
    """Probe video codec name and VideoProperties."""
    props = probe_video(video_path)
    codec = "h264"
    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "quiet",
                "-select_streams", "v:0",
                "-show_entries", "stream=codec_name",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if res.returncode == 0 and res.stdout.strip():
            codec = res.stdout.strip().splitlines()[0].strip().lower()
    except Exception:
        pass
    return codec, props


def _ensure_browser_playable_video(
    source_video: Path,
    cache_dir: Path,
    clip_id: str,
    lock: threading.Lock,
    force_proxy: bool = False,
) -> Path:
    """
    Return a browser-playable MP4 path. Streams source_video directly if already H.264 <= 1080p,
    otherwise lazily transcodes a 720p H.264+AAC faststart preview into cache_dir.
    """
    codec, props = _probe_codec_and_props(source_video)
    is_browser_safe = (
        not force_proxy
        and source_video.suffix.lower() == ".mp4"
        and codec == "h264"
        and props.height <= 1080
    )
    if is_browser_safe:
        return source_video

    cache_dir.mkdir(parents=True, exist_ok=True)
    preview_path = cache_dir / f"{clip_id}_preview.mp4"
    if preview_path.is_file() and preview_path.stat().st_size > 0:
        return preview_path

    with lock:
        if preview_path.is_file() and preview_path.stat().st_size > 0:
            return preview_path
        tmp_preview = cache_dir / f".{clip_id}_preview.tmp.mp4"
        cmd = [
            "ffmpeg", "-y",
            "-i", str(source_video),
            "-vf", "scale='min(1280,iw)':-2",
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "24",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
        ]
        if props.has_audio:
            cmd.extend(["-c:a", "aac", "-b:a", "128k"])
        else:
            cmd.append("-an")
        cmd.append(str(tmp_preview))
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if res.returncode != 0 or not tmp_preview.is_file():
            raise RuntimeError(f"Browser preview transcode failed ({res.returncode}): {res.stderr}")
        tmp_preview.replace(preview_path)
    return preview_path


class ReviewAppContext:
    """Shared state and thread-safe helpers for the review HTTP server."""

    def __init__(
        self,
        cfg: AppConfig,
        web_dist_dir: Optional[Path] = None,
        allow_cors: bool = False,
    ):
        self.cfg = cfg
        self.web_dist_dir = web_dist_dir or _DEFAULT_WEB_DIST
        self.allow_cors = allow_cors
        self.cfg.ensure_output_dir()
        self.cache_dir = self.cfg.output_dir / ".review_cache"
        self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        self._jobs_lock = threading.Lock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._clip_locks_guard = threading.Lock()
        self._clip_locks: Dict[str, threading.Lock] = {}
        self._props_cache: Dict[str, Dict[str, Any]] = {}

        # Restore any backed-up review state from cloud-synced state_file
        try:
            review_state = load_review_state(self.cfg.review.state_file)
            restored = restore_missing_metadata_from_review_state(
                review_state,
                self.cfg.output_dir,
                self.cfg.videos_dir if self.cfg.videos_dir.exists() else None,
            )
            if restored:
                logger.info("Restored %d metadata item(s) from %s", restored, self.cfg.review.state_file)
        except Exception as exc:
            logger.warning("Could not restore review state: %s", exc)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False)

    def _get_clip_lock(self, clip_id: str) -> threading.Lock:
        with self._clip_locks_guard:
            if clip_id not in self._clip_locks:
                self._clip_locks[clip_id] = threading.Lock()
            return self._clip_locks[clip_id]

    def validate_clip_id(self, clip_id: str) -> Path:
        if not clip_id or not _CLIP_ID_RE.match(clip_id) or ".." in clip_id:
            raise ValueError(f"Invalid clip_id: {clip_id}")
        meta_path = self.cfg.output_dir / f"{clip_id}_metadata.json"
        if not meta_path.is_file():
            raise FileNotFoundError(f"Metadata not found for clip: {clip_id}")
        return meta_path

    def resolve_source_video(self, meta: Dict[str, Any]) -> Optional[Path]:
        raw_src = meta.get("source_video")
        if isinstance(raw_src, str) and raw_src.strip():
            p = Path(raw_src)
            if p.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS and p.is_file():
                return p
            if self.cfg.videos_dir.exists():
                found = find_video_file(self.cfg.videos_dir, p.name)
                if found and found.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS:
                    return found
        for fn in meta.get("video_filenames") or []:
            if isinstance(fn, str) and self.cfg.videos_dir.exists():
                found = find_video_file(self.cfg.videos_dir, fn)
                if found and found.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS:
                    return found
        return None

    def _active_job_for_clip(self, clip_id: str) -> Optional[Dict[str, Any]]:
        with self._jobs_lock:
            for job in reversed(list(self._jobs.values())):
                if job.get("clip_id") == clip_id:
                    return dict(job)
        return None

    def list_items(self, status_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        upload_state = load_upload_state(self.cfg.youtube.state_file)
        items: List[Dict[str, Any]] = []
        for meta_path in sorted(self.cfg.output_dir.glob("*_metadata.json")):
            clip_id = meta_path.name[: -len("_metadata.json")]
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            completed_exists = (self.cfg.output_dir / f"{clip_id}_completed.mp4").is_file()
            review_status = meta.get("review_status") or "not_required"
            effective_status = "rendered" if completed_exists and review_status != "skipped" else review_status

            if status_filter and status_filter != "all":
                if status_filter == "rendered" and not completed_exists:
                    continue
                elif status_filter != "rendered" and review_status != status_filter:
                    continue

            inf = meta.get("inference") or {}
            src_video = meta.get("source_video")
            items.append({
                "clip_id": clip_id,
                "report_reference": meta.get("report_reference") or clip_id,
                "source_type": meta.get("source_type") or "police_report",
                "review_status": review_status,
                "effective_status": effective_status,
                "completed_exists": completed_exists,
                "uploaded": is_uploaded(upload_state, clip_id),
                "source_video_name": Path(src_video).name if src_video else (meta.get("video_filenames") or [None])[0],
                "incident_date": meta.get("incident_date"),
                "vehicle_registration": meta.get("vehicle_registration"),
                "suggested_youtube_title": meta.get("suggested_youtube_title") or "",
                "confidence_score": inf.get("confidence_score"),
                "confidence_level": inf.get("confidence_level"),
                "incident_category": inf.get("incident_category"),
                "uncertainty_reasons": inf.get("uncertainty_reasons") or [],
                "render_job": self._active_job_for_clip(clip_id),
            })
        return items

    def get_item(self, clip_id: str) -> Dict[str, Any]:
        meta_path = self.validate_clip_id(clip_id)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        src_path = self.resolve_source_video(meta)
        video_info: Optional[Dict[str, Any]] = None
        if src_path is not None:
            cache_key = str(src_path)
            if cache_key not in self._props_cache:
                try:
                    props = probe_video(src_path)
                    self._props_cache[cache_key] = {
                        "duration": props.duration,
                        "width": props.width,
                        "height": props.height,
                        "fps": props.fps,
                        "has_audio": props.has_audio,
                    }
                except Exception:
                    self._props_cache[cache_key] = {}
            video_info = self._props_cache.get(cache_key) or None

        return {
            "clip_id": clip_id,
            "metadata": meta,
            "source_video_exists": src_path is not None,
            "source_video_name": src_path.name if src_path else None,
            "completed_exists": (self.cfg.output_dir / f"{clip_id}_completed.mp4").is_file(),
            "video_info": video_info,
            "render_job": self._active_job_for_clip(clip_id),
        }

    def save_item(self, clip_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        meta_path = self.validate_clip_id(clip_id)
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        report = IncidentReportData.model_validate(raw)

        if "vehicle_registration" in payload:
            reg = payload["vehicle_registration"]
            report.vehicle_registration = str(reg).strip().upper() if reg else None
        if "vehicle_details" in payload:
            report.vehicle_details = payload["vehicle_details"] or None
        if "incident_date" in payload:
            report.incident_date = payload["incident_date"] or None
        if "location" in payload:
            report.location = payload["location"] or None
        if "suggested_youtube_title" in payload:
            report.suggested_youtube_title = str(payload["suggested_youtube_title"] or "").strip()
        if "suggested_youtube_description" in payload:
            report.suggested_youtube_description = str(payload["suggested_youtube_description"] or "").strip()
        if "explanation_screens" in payload and isinstance(payload["explanation_screens"], list):
            screens = [
                ExplanationScreen.model_validate({
                    "heading": str(s.get("heading", "")),
                    "body_text": str(s.get("body_text", "")).strip(),
                })
                for s in payload["explanation_screens"]
                if isinstance(s, dict) and str(s.get("body_text", "")).strip()
            ]
            if screens:
                report.explanation_screens = screens
        if "review_status" in payload and payload["review_status"] in {
            "needs_review", "approved", "auto_approved", "skipped", "not_required"
        }:
            report.review_status = payload["review_status"]

        if report.inference is None and report.source_type != "police_report":
            report.inference = VideoInferenceMeta()
        if report.inference is not None and "user_notes" in payload:
            report.inference.user_notes = payload["user_notes"] or None

        incident_ts = (
            float(payload["incident_timestamp"])
            if payload.get("incident_timestamp") is not None
            else raw.get("incident_timestamp")
        )
        if incident_ts is not None:
            report.incident_timestamp_seconds = float(incident_ts)
        thumbnail_ts = (
            float(payload["thumbnail_timestamp"])
            if payload.get("thumbnail_timestamp") is not None
            else raw.get("thumbnail_timestamp")
        )

        src_path = self.resolve_source_video(raw)
        matched_video = src_path or Path(raw.get("source_video") or f"{clip_id}.mp4")
        pdf_path = Path(raw["source_pdf"]) if raw.get("source_pdf") else None

        _, _, updated_meta = save_metadata_files(
            cfg=self.cfg,
            ref=clip_id,
            report_data=report,
            matched_video=matched_video,
            pdf_path=pdf_path,
            incident_ts=incident_ts,
            thumbnail_ts=thumbnail_ts,
        )
        return updated_meta

    def submit_render_job(self, clip_id: str) -> Dict[str, Any]:
        self.validate_clip_id(clip_id)
        job_id = str(uuid.uuid4())[:8]
        job = {
            "job_id": job_id,
            "type": "render",
            "clip_id": clip_id,
            "status": "queued",
            "error": None,
        }
        with self._jobs_lock:
            self._jobs[job_id] = job

        def _run() -> None:
            with self._jobs_lock:
                self._jobs[job_id]["status"] = "running"
            try:
                meta_path = self.validate_clip_id(clip_id)
                raw = json.loads(meta_path.read_text(encoding="utf-8"))
                report = IncidentReportData.model_validate(raw)
                src_video = self.resolve_source_video(raw)
                if src_video is None:
                    raise FileNotFoundError(f"Source video not found for {clip_id}")
                props = probe_video(src_video)
                inc_ts = raw.get("incident_timestamp")
                if inc_ts is None:
                    inc_ts = report.incident_timestamp_seconds
                if inc_ts is None:
                    inc_ts = props.duration / 2.0
                render_video_pipeline(
                    cfg=self.cfg,
                    ref=clip_id,
                    report_data=report,
                    matched_video=src_video,
                    props=props,
                    incident_ts=float(inc_ts),
                )
                with self._jobs_lock:
                    self._jobs[job_id]["status"] = "completed"
            except Exception as exc:
                logger.exception("Background render failed for %s: %s", clip_id, exc)
                with self._jobs_lock:
                    self._jobs[job_id]["status"] = "failed"
                    self._jobs[job_id]["error"] = str(exc)

        self._executor.submit(_run)
        return dict(job)

    def submit_scan_job(self, analyze_only: bool = False) -> Dict[str, Any]:
        job_id = str(uuid.uuid4())[:8]
        job = {
            "job_id": job_id,
            "type": "scan",
            "clip_id": None,
            "status": "queued",
            "error": None,
        }
        with self._jobs_lock:
            self._jobs[job_id] = job

        def _run() -> None:
            with self._jobs_lock:
                self._jobs[job_id]["status"] = "running"
            try:
                from .batch import run_unreported_batch

                run_unreported_batch(
                    videos_dir=self.cfg.videos_dir,
                    reports_dir=self.cfg.reports_dir,
                    output_dir=self.cfg.output_dir,
                    analyze_only=analyze_only,
                    review_state_file=str(self.cfg.review.state_file),
                )
                with self._jobs_lock:
                    self._jobs[job_id]["status"] = "completed"
            except Exception as exc:
                logger.exception("Background unreported scan failed: %s", exc)
                with self._jobs_lock:
                    self._jobs[job_id]["status"] = "failed"
                    self._jobs[job_id]["error"] = str(exc)

        self._executor.submit(_run)
        return dict(job)

    def list_jobs(self) -> List[Dict[str, Any]]:
        with self._jobs_lock:
            return [dict(j) for j in self._jobs.values()]


def make_handler(ctx: ReviewAppContext) -> type[BaseHTTPRequestHandler]:
    """Create a request handler bound to ReviewAppContext."""

    class ReviewHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.debug("HTTP %s - %s", self.address_string(), format % args)

        def _send_cors_headers(self) -> None:
            if ctx.allow_cors:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Range")

        def _send_json(self, status: int, data: Any) -> None:
            body = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self._send_cors_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}

        def _serve_video_file(self, video_path: Path) -> None:
            file_size = video_path.stat().st_size
            range_header = self.headers.get("Range")
            if range_header and range_header.startswith("bytes="):
                spec = range_header[len("bytes="):].split(",")[0].strip()
                start_str, _, end_str = spec.partition("-")
                start = int(start_str) if start_str else 0
                end = int(end_str) if end_str else file_size - 1
                end = min(end, file_size - 1)
                if start < 0 or start > end or start >= file_size:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                chunk_len = end - start + 1
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self._send_cors_headers()
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Content-Length", str(chunk_len))
                self.end_headers()
                with open(video_path, "rb") as f:
                    f.seek(start)
                    remaining = chunk_len
                    while remaining > 0:
                        buf = f.read(min(65536, remaining))
                        if not buf:
                            break
                        self.wfile.write(buf)
                        remaining -= len(buf)
                return

            self.send_response(HTTPStatus.OK)
            self._send_cors_headers()
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(file_size))
            self.end_headers()
            with open(video_path, "rb") as f:
                while True:
                    buf = f.read(65536)
                    if not buf:
                        break
                    self.wfile.write(buf)

        def _serve_static(self, req_path: str) -> None:
            dist = ctx.web_dist_dir.resolve()
            if not dist.is_dir():
                self._send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": f"React build not found at {dist}. Run 'cd web && npm run build'."},
                )
                return
            rel = req_path.lstrip("/") or "index.html"
            target = (dist / rel).resolve()
            if not target.is_relative_to(dist) or not target.is_file():
                target = dist / "index.html"
            if not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                return
            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", mime or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            try:
                if path == "/api/config":
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "card_background_color": ctx.cfg.video.card_background_color,
                            "card_text_color": ctx.cfg.video.card_text_color,
                        },
                    )
                    return

                if path == "/api/items":
                    status_filter = (qs.get("status") or [None])[0]
                    self._send_json(HTTPStatus.OK, {"items": ctx.list_items(status_filter)})
                    return

                if path == "/api/jobs":
                    self._send_json(HTTPStatus.OK, {"jobs": ctx.list_jobs()})
                    return

                if path.startswith("/api/items/"):
                    parts = path[len("/api/items/"):].split("/")
                    clip_id = unquote(parts[0])
                    if len(parts) == 1:
                        self._send_json(HTTPStatus.OK, ctx.get_item(clip_id))
                        return
                    if len(parts) == 2 and parts[1] == "video":
                        meta_path = ctx.validate_clip_id(clip_id)
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                        src_path = ctx.resolve_source_video(meta)
                        if src_path is None:
                            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Source video not found"})
                            return
                        force_proxy = (qs.get("proxy") or ["0"])[0] == "1"
                        playable = _ensure_browser_playable_video(
                            source_video=src_path,
                            cache_dir=ctx.cache_dir,
                            clip_id=clip_id,
                            lock=ctx._get_clip_lock(clip_id),
                            force_proxy=force_proxy,
                        )
                        self._serve_video_file(playable)
                        return

                if path.startswith("/api/"):
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})
                    return

                self._serve_static(path)
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except BrokenPipeError:
                pass
            except Exception as exc:
                logger.exception("Unhandled GET error for %s: %s", path, exc)
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            try:
                body = self._read_json_body()

                if path == "/api/scan-unreported":
                    analyze_only = bool(body.get("analyze_only", False))
                    job = ctx.submit_scan_job(analyze_only=analyze_only)
                    self._send_json(HTTPStatus.ACCEPTED, job)
                    return

                if path.startswith("/api/items/"):
                    parts = path[len("/api/items/"):].split("/")
                    clip_id = unquote(parts[0])
                    if len(parts) != 2:
                        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint"})
                        return
                    action = parts[1]

                    if action == "save":
                        updated = ctx.save_item(clip_id, body)
                        self._send_json(HTTPStatus.OK, {"metadata": updated})
                        return

                    if action == "render":
                        if body:
                            body.setdefault("review_status", "approved")
                            ctx.save_item(clip_id, body)
                        else:
                            ctx.save_item(clip_id, {"review_status": "approved"})
                        job = ctx.submit_render_job(clip_id)
                        self._send_json(HTTPStatus.ACCEPTED, job)
                        return

                    if action == "generate":
                        item = ctx.get_item(clip_id)
                        meta = item["metadata"]
                        src_path = ctx.resolve_source_video(meta)
                        duration = float((item.get("video_info") or {}).get("duration") or 0.0)
                        user_notes = str(body.get("user_notes") or "").strip()
                        if not user_notes:
                            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "user_notes is required"})
                            return
                        result = generate_copy_from_notes(
                            user_notes=user_notes,
                            source_video=src_path,
                            incident_date=body.get("incident_date") or meta.get("incident_date"),
                            vehicle_registration=body.get("vehicle_registration") or meta.get("vehicle_registration"),
                            incident_timestamp=body.get("incident_timestamp") if body.get("incident_timestamp") is not None else meta.get("incident_timestamp"),
                            duration=duration,
                            model=ctx.cfg.gemini_model,
                            api_key=ctx.cfg.gemini_api_key,
                            inspect_frames=bool(body.get("inspect_frames", True)),
                            channel_settings=ctx.cfg.channel,
                        )
                        self._send_json(HTTPStatus.OK, result)
                        return

                    if action == "read-plate":
                        item = ctx.get_item(clip_id)
                        meta = item["metadata"]
                        src_path = ctx.resolve_source_video(meta)
                        if src_path is None:
                            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Source video not found"})
                            return
                        duration = float((item.get("video_info") or {}).get("duration") or 0.0)
                        ts = float(body.get("timestamp") or meta.get("thumbnail_timestamp") or meta.get("incident_timestamp") or 0.0)
                        result = read_plate_at_timestamp(
                            source_video=src_path,
                            timestamp=ts,
                            duration=duration,
                            model=ctx.cfg.gemini_model,
                            api_key=ctx.cfg.gemini_api_key,
                        )
                        self._send_json(HTTPStatus.OK, result)
                        return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint"})
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except FileNotFoundError as exc:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except Exception as exc:
                logger.exception("Unhandled POST error for %s: %s", path, exc)
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

    return ReviewHandler


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    parser = argparse.ArgumentParser(
        description="Start the local React web app to review unreported cycling clips."
    )
    parser.add_argument("--config", help="Path to custom config.yaml file.")
    parser.add_argument("--output-dir", help="Override output directory.")
    parser.add_argument("--videos-dir", help="Override videos directory.")
    parser.add_argument("--reports-dir", help="Override reports directory.")
    parser.add_argument("--review-state-file", help="Override video_review_state.json path.")
    parser.add_argument("--host", help="Bind host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, help="Bind port (default: 8765).")
    parser.add_argument("--dev", action="store_true", help="Enable CORS headers for Vite dev server.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging.")
    args = parser.parse_args(argv)

    if args.verbose:
        logger.setLevel(logging.DEBUG)

    cfg = load_config(
        config_path=args.config,
        reports_dir=args.reports_dir,
        videos_dir=args.videos_dir,
        output_dir=args.output_dir,
        review_state_file=args.review_state_file,
    )
    host = args.host or cfg.review.host
    port = args.port or cfg.review.port

    if host not in {"127.0.0.1", "localhost", "::1"}:
        logger.warning(
            "SECURITY WARNING: Binding review server to %s without authentication. "
            "Do not expose this server on untrusted networks.",
            host,
        )

    ctx = ReviewAppContext(cfg=cfg, allow_cors=args.dev)
    server = ThreadingHTTPServer((host, port), make_handler(ctx))

    logger.info("=" * 60)
    logger.info("Cycling Video Review Web App")
    logger.info("URL: http://%s:%d", host, port)
    logger.info("Output Dir: %s", cfg.output_dir)
    logger.info("Review State Backup: %s", cfg.review.state_file)
    logger.info("=" * 60)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down review server...")
    finally:
        server.server_close()
        ctx.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
