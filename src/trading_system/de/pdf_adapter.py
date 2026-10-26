"""Local text-PDF library adapter; no OCR, network or model calls."""

from io import BytesIO

from pypdf import PdfReader


def read_pdf_pages(content: bytes) -> list[str]:
    reader = PdfReader(BytesIO(content), strict=True)
    if reader.is_encrypted:
        raise ValueError("Encrypted PDF unsupported")
    pages = [page.extract_text() or "" for page in reader.pages]
    if not pages or not any(p.strip() for p in pages):
        raise ValueError("No text layer")
    return pages
