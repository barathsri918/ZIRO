"""Single-call LLM orchestrator combining extraction, plain-language explanation, and diet.

Why this module exists:
- Reduces API usage from 3 separate LLM calls per document to 1 single call
  (critical for rate-limited / free-tier APIs like Groq).
- Preserves every safety boundary: the LLM still only extracts and rewords;
  deterministic Python (`validate_document`, `build_schedule`) still verifies
  `source_quote`, parses frequencies, checks allergies/conflicts, and builds
  the schedule. Unverified medicines are stripped from explanations in Python.
"""

import json
from typing import Literal, Optional
from pydantic import BaseModel

from agent._llm import LLMCallError, call_llm_structured
from agent.diet import DietAndRedFlags, DietLLMOutput
from agent.explain import PlainLanguageExplanation
from agent.schedule import MedicationSchedule, build_schedule
from agent.schemas import Document
from agent.validate import UNVERIFIED_STATUS, ValidationResult, validate_document

COMBINED_SYSTEM_PROMPT = """You are a strict clinical document extractor and patient-education writer.
In a SINGLE JSON response, produce three sections: `document`, `explanation`, and `diet`.

=== SECTION 1: `document` (VERBATIM EXTRACTION) ===
1. Copy values VERBATIM from the discharge summary. Do NOT paraphrase, normalize, correct spelling, or reformat.
2. If a field is not explicitly present in the document, set it to null. NEVER guess, infer, or complete missing information.
3. Do NOT calculate doses, invent meal timings, or convert abbreviations (keep "BD", "1-0-1", "HS", "AC", "PC" exactly as written).
4. For EVERY medicine in `document.medicines`, `source_quote` MUST be an exact, contiguous substring copied character-for-character from the document.
5. If no medicines, allergies, procedures, or warning signs are mentioned, set those fields to null.

=== SECTION 2: `explanation` (PLAIN LANGUAGE AT ~CLASS-6 LEVEL) ===
1. Rewrite `document.diagnosis` and each medicine's purpose in simple, clear language in the requested `language` (English or Hindi).
2. Use ONLY facts explicitly present in the document. Do NOT add medical claims, doses, frequencies, or advice not in the document.
3. For each medicine, explain its purpose ONLY if clear from the document. If not stated, set `purpose` to:
   - English: "ask your doctor what this is for"
   - Hindi: "अपने डॉक्टर से पूछें कि यह दवा किस लिए है"
4. If `language` is "Hindi", write `diagnosis_plain` and `purpose` in simple everyday Hindi (Devanagari script).

=== SECTION 3: `diet` (GENERAL GUIDANCE & GENERAL RED FLAGS) ===
1. Provide practical `dos` and `donts` (3 to 6 short items each) tailored to the condition, procedures, and `patient_dietary_habits`.
2. Respect ALL listed allergies (both from the document and `extra_allergies`); never recommend any food or ingredient related to an allergy.
3. Provide `general_warning_signs` (2 to 4 short items) ONLY if a condition is present; otherwise return an empty list. Do NOT repeat warning signs already in `document.warning_signs_in_document`.
4. Do NOT prescribe medications, doses, or claim this replaces a doctor's plan.
5. If `language` is "Hindi", write all `diet` items in simple everyday Hindi (Devanagari script).
"""


class CombinedLLMOutput(BaseModel):
    """Single-call structured output combining extraction, explanation, and diet."""

    document: Document
    explanation: PlainLanguageExplanation
    diet: DietLLMOutput


class AnalysisResult(BaseModel):
    """Complete validated care-card bundle returned to the UI."""

    doc: Document
    validation: ValidationResult
    schedule: MedicationSchedule
    explanation: PlainLanguageExplanation
    diet_red_flags: DietAndRedFlags


def analyze_discharge_summary(
    document_text: str,
    *,
    language: Literal["English", "Hindi"] = "English",
    dietary_habits: Optional[str] = None,
    extra_allergies: Optional[list[str]] = None,
) -> AnalysisResult:
    """Run extraction, explanation, and diet in ONE LLM call, then run deterministic safety checks."""
    if not document_text or not document_text.strip():
        raise ValueError("Cannot analyze empty document text.")

    context_meta = {
        "target_language": language,
        "patient_dietary_habits": dietary_habits.strip() if dietary_habits and dietary_habits.strip() else None,
        "extra_allergies": [a.strip() for a in (extra_allergies or []) if a and a.strip()] or None,
    }

    user_prompt = (
        f"Parameters:\n{json.dumps(context_meta, ensure_ascii=False, indent=2)}\n\n"
        "--- DISCHARGE SUMMARY START ---\n"
        f"{document_text}\n"
        "--- DISCHARGE SUMMARY END ---"
    )

    llm_out = call_llm_structured(
        system_instruction=COMBINED_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=CombinedLLMOutput,
    )

    doc = llm_out.document
    validation = validate_document(doc, document_text, extra_allergies=extra_allergies)
    schedule = build_schedule(validation)

    # Strip any unverified medicines from the explanation so hallucinations never surface.
    verified_or_unclear_names = {
        vm.medicine.name.strip().casefold()
        for vm in validation.validated_medicines
        if vm.status != UNVERIFIED_STATUS
    }
    filtered_purposes = [
        mp
        for mp in llm_out.explanation.medicine_purposes
        if mp.name.strip().casefold() in verified_or_unclear_names
    ]
    explanation = PlainLanguageExplanation(
        language=language,
        diagnosis_plain=llm_out.explanation.diagnosis_plain,
        medicine_purposes=filtered_purposes,
    )

    doc_warnings = [w.strip() for w in (doc.warning_signs_in_document or []) if w and w.strip()]
    diet_red_flags = DietAndRedFlags(
        diet_label="General guidance",
        dos=llm_out.diet.dos,
        donts=llm_out.diet.donts,
        red_flags_from_document=doc_warnings,
        red_flags_general_heading="General guidance (not from your document)",
        red_flags_general=llm_out.diet.general_warning_signs,
    )

    return AnalysisResult(
        doc=doc,
        validation=validation,
        schedule=schedule,
        explanation=explanation,
        diet_red_flags=diet_red_flags,
    )


__all__ = ["AnalysisResult", "CombinedLLMOutput", "analyze_discharge_summary", "LLMCallError"]
