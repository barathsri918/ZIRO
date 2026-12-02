"""Stage 5: Diet guidance and separated red-flag warnings.

Why this module is structured this way:
- Uses a separate Gemini call with its own Pydantic schema (`DietLLMOutput`),
  temperature=0, and allergy-aware instructions.
- Explicitly labels diet advice as "General guidance".
- Keeps `warning_signs_in_document` strictly separate from any generic
  condition-based red flags, which are placed under the separate heading
  "General guidance (not from your document)" and never merged.
"""

import json
from typing import Literal, Optional
from pydantic import BaseModel, Field
from agent._llm import LLMCallError, call_gemini_structured
from agent.schemas import Document

DIET_SYSTEM_PROMPT = """You are a patient nutrition and discharge-care assistant.
Provide practical, culturally familiar diet dos and don'ts as short bullet items,
plus optional general warning signs for the patient's condition.

STRICT SAFETY RULES:
1. Respect ALL listed allergies (never recommend any food or ingredient related to an allergy).
2. Respect the patient's existing dietary habits (e.g., vegetarian, diabetic-friendly home cooking).
3. Keep `dos` and `donts` as short, clear lists (3 to 6 items each) at a simple reading level.
4. Keep `general_warning_signs` as a short list (2 to 4 items) of general red flags for the
   condition ONLY if a condition is provided; otherwise return an empty list. Do NOT repeat
   items already present in `already_listed_warning_signs`.
5. Do NOT prescribe medications, doses, or claim this replaces a doctor's dietitian plan.
6. If language is "Hindi", write all items in simple, everyday Hindi (Devanagari script).
"""


class DietLLMOutput(BaseModel):
    """Schema returned by Gemini for diet and general red flags."""

    dos: list[str] = Field(default_factory=list, description="Short list of foods/habits to include.")
    donts: list[str] = Field(default_factory=list, description="Short list of foods/habits to avoid.")
    general_warning_signs: list[str] = Field(
        default_factory=list,
        description="Short list of general red flags for the condition (not from the document).",
    )


class DietAndRedFlags(BaseModel):
    """Final separated diet guidance and red-flag lists for UI and PDF rendering."""

    diet_label: str = "General guidance"
    dos: list[str] = Field(default_factory=list)
    donts: list[str] = Field(default_factory=list)
    red_flags_from_document: list[str] = Field(default_factory=list)
    red_flags_general_heading: str = "General guidance (not from your document)"
    red_flags_general: list[str] = Field(default_factory=list)


def generate_diet_and_red_flags(
    doc: Document,
    *,
    dietary_habits: Optional[str] = None,
    extra_allergies: Optional[list[str]] = None,
    language: Literal["English", "Hindi"] = "English",
) -> DietAndRedFlags:
    """Generate allergy-safe diet dos/don'ts and keep document vs general red flags separate."""
    combined_allergies = list(doc.allergies or [])
    if extra_allergies:
        combined_allergies.extend(a.strip() for a in extra_allergies if a and a.strip())

    doc_warnings = [w.strip() for w in (doc.warning_signs_in_document or []) if w and w.strip()]

    payload = {
        "language": language,
        "condition": doc.diagnosis,
        "procedures": doc.procedures,
        "allergies": combined_allergies or None,
        "patient_dietary_habits": dietary_habits.strip() if dietary_habits and dietary_habits.strip() else None,
        "already_listed_warning_signs": doc_warnings or None,
    }

    user_prompt = (
        f"Target language: {language}\n"
        "Generate general diet dos/don'ts and general condition warning signs for:\n\n"
        f"{json.dumps(payload, ensure_ascii=False, indent=2)}"
    )

    llm_out = call_gemini_structured(
        system_instruction=DIET_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=DietLLMOutput,
    )

    return DietAndRedFlags(
        diet_label="General guidance",
        dos=llm_out.dos,
        donts=llm_out.donts,
        red_flags_from_document=doc_warnings,
        red_flags_general_heading="General guidance (not from your document)",
        red_flags_general=llm_out.general_warning_signs,
    )


__all__ = ["DietLLMOutput", "DietAndRedFlags", "generate_diet_and_red_flags", "LLMCallError"]
