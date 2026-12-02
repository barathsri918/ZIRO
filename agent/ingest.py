"""In-memory text extraction and readability gate for discharge summaries.

Why this gate exists:
- Scanned or image-only PDFs yield empty or garbled text from pdfplumber.
- Sending empty or noisy text to an LLM risks hallucinated medications.
- We stop the pipeline before any LLM call when text is unreadable.
- Everything is processed strictly in memory; nothing is written to disk or logged.
"""

import io
from typing import BinaryIO, Literal, Optional
import pdfplumber
from pydantic import BaseModel

MIN_TEXT_LENGTH = 200
MIN_ALNUM_RATIO = 0.50


class IngestResult(BaseModel):
    """Outcome of ingesting a PDF or pasted text."""

    status: Literal["ok", "scanned_or_unreadable"]
    text: str = ""
    page_count: int = 0
    message: Optional[str] = None


def _is_readable_text(text: str) -> bool:
    """Return True only if text has enough alphanumeric content to be reliable.

    Short snippets (< 200 chars) or strings dominated by punctuation/OCR noise
    cannot safely represent a discharge summary.
    """
    stripped = text.strip()
    if len(stripped) < MIN_TEXT_LENGTH:
        return False

    alnum_count = sum(1 for ch in stripped if ch.isalnum())
    return (alnum_count / len(stripped)) >= MIN_ALNUM_RATIO


def extract_text_from_pdf(pdf_source: bytes | BinaryIO) -> tuple[str, int]:
    """Extract text from an in-memory PDF without touching disk."""
    stream = io.BytesIO(pdf_source) if isinstance(pdf_source, (bytes, bytearray)) else pdf_source
    # Reset stream position in case the caller already read from it.
    if hasattr(stream, "seek"):
        stream.seek(0)

    pages_text: list[str] = []
    with pdfplumber.open(stream) as pdf:
        page_count = len(pdf.pages)
        for page in pdf.pages:
            page_text = page.extract_text() or ""
            if page_text.strip():
                pages_text.append(page_text.strip())

    return "\n".join(pages_text), page_count


def ingest_document(
    *,
    pdf_bytes: Optional[bytes | BinaryIO] = None,
    pasted_text: Optional[str] = None,
) -> IngestResult:
    """Ingest either a PDF or pasted text and enforce the readability gate.

    Returns status='scanned_or_unreadable' if the input is too short or mostly
    non-alphanumeric so the caller halts before invoking any LLM.
    """
    if pdf_bytes is not None and pasted_text is not None and pasted_text.strip():
        return IngestResult(
            status="scanned_or_unreadable",
            text="",
            page_count=0,
            message="Please provide either a PDF upload OR pasted text, not both at the same time.",
        )

    if pdf_bytes is not None:
        try:
            extracted, page_count = extract_text_from_pdf(pdf_bytes)
        except Exception:
            return IngestResult(
                status="scanned_or_unreadable",
                text="",
                page_count=0,
                message="Could not read this PDF. Please upload a clearer text-based PDF or paste the text directly.",
            )
    elif pasted_text is not None:
        extracted = pasted_text.strip()
        page_count = 1 if extracted else 0
    else:
        return IngestResult(
            status="scanned_or_unreadable",
            text="",
            page_count=0,
            message="No document provided. Please upload a PDF or paste your discharge summary text.",
        )

    if not _is_readable_text(extracted):
        return IngestResult(
            status="scanned_or_unreadable",
            text=extracted,
            page_count=page_count,
            message=(
                "This document appears to be scanned, blurry, or too short to read safely. "
                "Please upload a clearer text-based PDF or paste the discharge summary text."
            ),
        )

    return IngestResult(
        status="ok",
        text=extracted,
        page_count=page_count,
    )
