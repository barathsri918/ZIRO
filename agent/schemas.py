"""Pydantic v2 schemas for document ingestion and structured extraction.

Every optional field defaults to None (null in JSON) because missing clinical
information must never be guessed or silently filled in.
"""

from typing import Optional
from pydantic import BaseModel, Field


class Medicine(BaseModel):
    """A single medication entry extracted verbatim from a discharge summary."""

    name: str = Field(
        ...,
        description="Medication name exactly as written in the document.",
    )
    dose: Optional[str] = Field(
        default=None,
        description="Strength/dose as written (e.g., '500 mg'), or null if absent.",
    )
    route: Optional[str] = Field(
        default=None,
        description="Route of administration as written (e.g., 'oral', 'IV'), or null if absent.",
    )
    frequency_as_written: Optional[str] = Field(
        default=None,
        description="Dosing frequency/schedule text as written (e.g., 'BD', '1-0-1'), or null if absent.",
    )
    meal_timing: Optional[str] = Field(
        default=None,
        description="Food/meal instruction as written (e.g., 'after food', 'AC'), or null if absent.",
    )
    duration: Optional[str] = Field(
        default=None,
        description="Course duration as written (e.g., '5 days'), or null if absent.",
    )
    source_quote: str = Field(
        ...,
        description="Exact contiguous substring from the source document supporting this medicine.",
    )


class Document(BaseModel):
    """Structured representation of a discharge summary.

    Any field not explicitly stated in the source document must remain None.
    """

    diagnosis: Optional[str] = Field(
        default=None,
        description="Primary diagnosis or diagnoses as stated in the document, or null if absent.",
    )
    procedures: Optional[list[str]] = Field(
        default=None,
        description="Procedures or surgeries performed as stated, or null if absent.",
    )
    allergies: Optional[list[str]] = Field(
        default=None,
        description="Documented drug or food allergies as stated, or null if absent.",
    )
    medicines: Optional[list[Medicine]] = Field(
        default=None,
        description="List of discharge medications extracted verbatim, or null if absent.",
    )
    follow_up_date: Optional[str] = Field(
        default=None,
        description="Follow-up appointment date as written, or null if absent.",
    )
    follow_up_department: Optional[str] = Field(
        default=None,
        description="Follow-up department or clinic as written, or null if absent.",
    )
    warning_signs_in_document: Optional[list[str]] = Field(
        default=None,
        description="Red-flag / warning signs explicitly listed in the document, or null if absent.",
    )
