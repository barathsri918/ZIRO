"""Stage 4: Plain-language explanation (English or Hindi) at ~class-6 reading level.

Why this module receives only already-validated fields:
- The LLM only REWORDS verified clinical facts; it never sees unverified drugs
  and never invents doses, schedules, or unsupported medical claims.
"""

import json
from typing import Literal, Optional
from pydantic import BaseModel, Field
from agent._llm import LLMCallError, call_gemini_structured
from agent.schemas import Document
from agent.validate import UNVERIFIED_STATUS, ValidationResult


class MedicineExplanation(BaseModel):
    """Plain-language purpose of a single verified/unclear medicine."""

    name: str
    purpose: str = Field(
        ...,
        description=(
            "Simple ~class-6 explanation of what this medicine is for based ONLY on the "
            "document, or 'ask your doctor what this is for' (or Hindi equivalent) if not stated."
        ),
    )


class PlainLanguageExplanation(BaseModel):
    """Plain-language rewrite of diagnosis and medicine purposes."""

    language: Literal["English", "Hindi"]
    diagnosis_plain: str = Field(
        ...,
        description="Plain-language explanation of the diagnosis at ~class-6 reading level.",
    )
    medicine_purposes: list[MedicineExplanation] = Field(default_factory=list)


EXPLAIN_SYSTEM_PROMPT = """You are a careful patient-education writer.
Your ONLY job is to rewrite the provided validated diagnosis and medicine list in simple,
clear language at a ~class-6 reading level in the requested language (English or Hindi).

STRICT SAFETY RULES:
1. Use ONLY the information provided in the JSON input.
2. Do NOT add new medical claims, doses, frequencies, or advice that are not in the input.
3. For each medicine, explain its purpose ONLY if it is clear from the provided diagnosis,
   procedures, or source_quote.
4. If the document does not state what a medicine is for, set `purpose` to:
   - English: "ask your doctor what this is for"
   - Hindi: "अपने डॉक्टर से पूछें कि यह दवा किस लिए है"
5. If language is "Hindi", write `diagnosis_plain` and `purpose` in simple, everyday Hindi (Devanagari script).
"""


def explain_document(
    doc: Document,
    validation: ValidationResult,
    language: Literal["English", "Hindi"] = "English",
) -> PlainLanguageExplanation:
    """Rewrite validated diagnosis and medicine purposes in plain English or Hindi."""
    # Pass only verified or unclear (document-present) medicines; exclude unverified ones.
    allowed_meds = [
        {
            "name": vm.medicine.name,
            "source_quote": vm.medicine.source_quote,
        }
        for vm in validation.validated_medicines
        if vm.status != UNVERIFIED_STATUS
    ]

    payload: dict[str, Optional[object]] = {
        "language": language,
        "diagnosis": doc.diagnosis,
        "procedures": doc.procedures,
        "medicines": allowed_meds,
    }

    user_prompt = (
        f"Target language: {language}\n"
        "Rewrite the validated facts below at a ~class-6 reading level:\n\n"
        f"{json.dumps(payload, ensure_ascii=False, indent=2)}"
    )

    return call_gemini_structured(
        system_instruction=EXPLAIN_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=PlainLanguageExplanation,
    )


__all__ = [
    "MedicineExplanation",
    "PlainLanguageExplanation",
    "explain_document",
    "LLMCallError",
]
