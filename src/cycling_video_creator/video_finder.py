"""Locate video file(s) referenced in police reports."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

SUPPORTED_VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".wmv"}
_VIDEO_REF_RE = re.compile(
    r"(?:[A-Za-z]{1,6}/\d+\s*[-:]?\s*)?[A-Za-z0-9_\-]+(?:[ ][A-Za-z0-9_\-]+)*\.(?:mp4|mov|mkv|avi|m4v|wmv)",
    re.IGNORECASE,
)
_LEADING_DATE_RE = re.compile(r"(\d{8})")

# Process-level cache of recursive directory listings keyed by resolved videos_dir
_VIDEO_INDEX_CACHE: Dict[Path, List[Path]] = {}


def clear_video_index_cache() -> None:
    """Clear the cached directory listings (useful between independent batch runs or tests)."""
    _VIDEO_INDEX_CACHE.clear()


def sanitize_filename_candidate(name: str) -> str:
    """Clean candidate filenames of punctuation, quotes, trailing spaces, and police exhibit prefixes (e.g. 'EX/1 ')."""
    cleaned = name.strip().strip("'\"[](),;")
    # Strip police portal exhibit prefixes like 'EX/1 ', 'EX/2 - '
    cleaned = re.sub(r"^[A-Za-z]{1,6}/\d+\s*[-:]?\s*", "", cleaned)
    return cleaned.strip()


def _list_videos(search_dir: Path) -> List[Path]:
    """Recursively list all supported video files under search_dir."""
    return [
        p for p in search_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS
    ]


_UK_PLATE_RE = re.compile(r"(?<![A-Z0-9])([A-Z]{2}[0-9]{2}\s?[A-Z]{3})(?![A-Z0-9])", re.IGNORECASE)


def _conflicts_with_expected_reg(stem: str, expected_reg: Optional[str]) -> bool:
    """Return True if stem contains a UK registration plate that differs from expected_reg."""
    if not expected_reg:
        return False
    expected_norm = re.sub(r"\s+", "", expected_reg).upper()
    if not re.match(r"^[A-Z]{2}[0-9O]{2}[A-Z0-9]{3}$", expected_norm):
        return False
    found_plates = [re.sub(r"\s+", "", m).upper() for m in _UK_PLATE_RE.findall(stem)]
    if not found_plates:
        return False
    return expected_norm not in found_plates


def _match_video_in_list(
    video_files: List[Path],
    target: str,
    target_stem: str,
    expected_reg: Optional[str] = None,
) -> Optional[Path]:
    """Match target filename or stem against a pre-collected list of video paths."""
    # 1. Exact case-insensitive filename match (including extension)
    for vf in video_files:
        if vf.name.lower() == target.lower():
            return vf

    # 2. Stem match with supported video extensions
    for vf in video_files:
        if vf.stem.lower() == target_stem:
            return vf

    # 3. Flexible substring match if the candidate is unique (and doesn't belong to a different plate)
    substring_matches = [
        vf for vf in video_files
        if (target_stem in vf.stem.lower() or vf.stem.lower() in target.lower())
        and not _conflicts_with_expected_reg(vf.stem, expected_reg)
    ]
    if len(substring_matches) == 1:
        return substring_matches[0]

    return None


def find_video_file(
    videos_dir: Path,
    candidate_name: str,
    use_cache: bool = True,
    expected_reg: Optional[str] = None,
) -> Optional[Path]:
    """
    Search videos_dir recursively for candidate_name.
    Uses fast paths (direct path + leading year subfolder like '2026/') and caches
    the full recursive directory listing per videos_dir to avoid repeated slow NAS walks.
    """
    if not videos_dir.exists():
        raise FileNotFoundError(f"Videos directory does not exist: {videos_dir}")

    target = sanitize_filename_candidate(candidate_name)
    if not target:
        return None

    target_path = Path(target)
    target_stem = target_path.stem.lower()

    # Fast path 0: Exact file at root of videos_dir
    direct = videos_dir / target
    if direct.is_file():
        return direct

    resolved_root = videos_dir.resolve()

    # Fast path 1: If already indexed in cache, search the cached index directly in memory
    if use_cache and resolved_root in _VIDEO_INDEX_CACHE:
        return _match_video_in_list(
            _VIDEO_INDEX_CACHE[resolved_root], target, target_stem, expected_reg=expected_reg
        )

    # Fast path 2: If filename starts with a 4-digit year (e.g. 20261103_...), check that year folder first
    year_match = re.match(r"^(20\d{2})", target)
    if year_match:
        year_dir = videos_dir / year_match.group(1)
        if year_dir.is_dir():
            direct_year = year_dir / target
            if direct_year.is_file():
                return direct_year
            found = _match_video_in_list(
                _list_videos(year_dir), target, target_stem, expected_reg=expected_reg
            )
            if found:
                return found

    # Full recursive scan fallback (cached for subsequent lookups in the same process/batch)
    all_videos = _list_videos(videos_dir)
    if use_cache:
        _VIDEO_INDEX_CACHE[resolved_root] = all_videos
    return _match_video_in_list(all_videos, target, target_stem, expected_reg=expected_reg)


def find_all_matching_videos(
    videos_dir: Path,
    candidate_names: List[str],
    use_cache: bool = True,
    expected_reg: Optional[str] = None,
) -> List[Path]:
    """Find video files for all candidate names provided."""
    matched: List[Path] = []
    seen = set()
    for name in candidate_names:
        found = find_video_file(videos_dir, name, use_cache=use_cache, expected_reg=expected_reg)
        if found and str(found) not in seen:
            matched.append(found)
            seen.add(str(found))
    return matched


def derive_clip_id(
    video_path: Path,
    existing_ids: Optional[Set[str]] = None,
    root_dir: Optional[Path] = None,
) -> str:
    """Derive a deterministic, filesystem-safe clip ID from a video filename."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", video_path.stem).strip("_")
    base_id = cleaned or "clip"
    if existing_ids is None or base_id not in existing_ids:
        return base_id

    try:
        rel = str(video_path.resolve().relative_to(root_dir.resolve())) if root_dir else str(video_path)
    except Exception:
        rel = str(video_path)
    short_hash = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:6]
    candidate = f"{base_id}_{short_hash}"
    counter = 2
    while candidate in existing_ids:
        candidate = f"{base_id}_{short_hash}_{counter}"
        counter += 1
    return candidate


def collect_reported_video_names(
    reports_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
) -> Set[str]:
    """
    Collect lowercased filenames, stems, and resolved paths of videos already linked
    to a police report PDF (100% local, zero Gemini API calls) or police-report metadata.
    """
    reported: Set[str] = set()

    def _add_candidate(raw: str) -> None:
        cleaned = sanitize_filename_candidate(raw)
        if not cleaned:
            return
        p = Path(cleaned)
        reported.add(p.name.lower())
        if p.stem:
            reported.add(p.stem.lower())

    if reports_dir is not None and reports_dir.exists() and reports_dir.is_dir():
        from .report_parser import extract_raw_pdf_text

        for pdf_path in sorted(reports_dir.rglob("*.pdf")):
            if not pdf_path.is_file():
                continue
            try:
                raw_text = extract_raw_pdf_text(pdf_path)
            except Exception:
                continue
            for match in _VIDEO_REF_RE.findall(raw_text):
                _add_candidate(match)

    if output_dir is not None and output_dir.exists() and output_dir.is_dir():
        for meta_path in sorted(output_dir.glob("*_metadata.json")):
            if not meta_path.is_file():
                continue
            try:
                data = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            src_type = data.get("source_type") or "police_report"
            if src_type != "police_report":
                continue
            src_video = data.get("source_video")
            if isinstance(src_video, str) and src_video.strip():
                _add_candidate(Path(src_video).name)
                try:
                    reported.add(str(Path(src_video).resolve()).lower())
                except Exception:
                    pass
            for fn in data.get("video_filenames") or []:
                if isinstance(fn, str):
                    _add_candidate(fn)

    return reported


def discover_unreported_videos(
    videos_dir: Path,
    reports_dir: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    use_cache: bool = True,
) -> List[Tuple[str, Path]]:
    """
    Discover videos in videos_dir that are NOT referenced by any police report PDF
    or police-report metadata. Returns sorted (clip_id, video_path) tuples.
    """
    if not videos_dir.exists():
        raise FileNotFoundError(f"Videos directory does not exist: {videos_dir}")

    resolved_root = videos_dir.resolve()
    if use_cache and resolved_root in _VIDEO_INDEX_CACHE:
        all_videos = list(_VIDEO_INDEX_CACHE[resolved_root])
    else:
        all_videos = _list_videos(videos_dir)
        if use_cache:
            _VIDEO_INDEX_CACHE[resolved_root] = list(all_videos)

    reported = collect_reported_video_names(reports_dir=reports_dir, output_dir=output_dir)

    unreported_paths: List[Path] = []
    for vf in all_videos:
        if vf.name.lower() in reported or vf.stem.lower() in reported:
            continue
        try:
            if str(vf.resolve()).lower() in reported:
                continue
        except Exception:
            pass
        unreported_paths.append(vf)

    def _sort_key(p: Path) -> Tuple[str, str, str]:
        m = _LEADING_DATE_RE.search(p.stem)
        date_key = m.group(1) if m else "99999999"
        return (date_key, p.name.lower(), str(p))

    unreported_paths.sort(key=_sort_key)

    results: List[Tuple[str, Path]] = []
    used_ids: Set[str] = set()
    for vf in unreported_paths:
        clip_id = derive_clip_id(vf, existing_ids=used_ids, root_dir=videos_dir)
        used_ids.add(clip_id)
        results.append((clip_id, vf))

    return results
