from __future__ import annotations

from pathlib import Path
from pypdf import PdfReader


def extract_text_from_pdf(pdf_path: Path) -> str:
    """Extract clean readable text from an uploaded PDF resume."""
    reader = PdfReader(str(pdf_path))
    pages: list[str] = []
    for page in reader.pages:
        text = page.extract_text() or ""
        cleaned = "\n".join(line.rstrip() for line in text.splitlines() if line.strip())
        if cleaned:
            pages.append(cleaned)
    return "\n\n".join(pages).strip()
