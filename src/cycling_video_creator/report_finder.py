"""Find police report PDF matching a given reference number."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Optional


def normalize_ref(ref: str) -> str:
    """Strip common non-alphanumeric punctuation for flexible matching."""
    return re.sub(r"[^a-zA-Z0-9]", "", ref).lower()


def find_report_pdf(reports_dir: Path, report_ref: str) -> Optional[Path]:
    """
    Search reports_dir recursively for a PDF matching report_ref.
    
    1. Checks for exact or substring matches in the filename.
    2. Checks for normalized alphanumeric matches in the filename.
    3. Scans PDF text content for the reference if pypdf is available.
    """
    if not reports_dir.exists():
        raise FileNotFoundError(f"Reports directory does not exist: {reports_dir}")

    clean_ref = report_ref.strip()
    norm_ref = normalize_ref(clean_ref)

    pdf_files: List[Path] = sorted(
        p for p in reports_dir.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf"
    )

    if not pdf_files:
        return None

    # Step 1: Exact stem match in filename
    for pdf in pdf_files:
        if pdf.stem.lower() == clean_ref.lower() or (norm_ref and normalize_ref(pdf.stem) == norm_ref):
            return pdf

    # Step 2: Substring match in filename
    for pdf in pdf_files:
        if clean_ref.lower() in pdf.name.lower():
            return pdf

    # Step 3: Normalized substring match in filename
    for pdf in pdf_files:
        if norm_ref and norm_ref in normalize_ref(pdf.stem):
            return pdf

    # Step 3: Content search using pypdf if available
    try:
        import pypdf
        for pdf in pdf_files:
            try:
                reader = pypdf.PdfReader(str(pdf))
                for page in reader.pages:
                    text = page.extract_text() or ""
                    if clean_ref.lower() in text.lower() or (norm_ref and norm_ref in normalize_ref(text)):
                        return pdf
            except Exception:
                continue
    except ImportError:
        # Fallback raw byte scan for ASCII reference string inside PDF
        ref_bytes = clean_ref.encode("utf-8")
        for pdf in pdf_files:
            try:
                content = pdf.read_bytes()
                if ref_bytes in content:
                    return pdf
            except Exception:
                continue

    return None
