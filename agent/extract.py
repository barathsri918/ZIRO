"""Stage 2: Verbatim structured extraction from discharge summary text.

Why this module exists:
- Uses Gemini ONLY as a verbatim extractor constrained to the Document Pydantic schema.
- Explicitly forbids inferring, correcting, or completing missing fields.
- Requires an exact contiguous `source_quote` for every medicine so Stage 3
  deterministic code can verify that the LLM did not hallucinate a drug.
"""

from agent._llm import LLMCallError, call_gemini_structured
from agent.schemas import Document

EXTRACTION_SYSTEM_PROMPT = """You are a strict clinical document extractor.
Your ONLY job is to copy facts verbatim from the provided discharge summary into the JSON schema.

RULES:
1. Copy values VERBATIM from the document. Do NOT paraphrase, normalize, correct spelling, or reformat.
2. If a field is not explicitly present in the document, set it to null. NEVER guess, infer, or complete missing information.
3. Do NOT calculate doses, invent meal timings, or convert abbreviations (e.g., keep "BD", "1-0-1", "HS", "AC" exactly as written).
4. For EVERY medicine in `medicines`, `source_quote` MUST be an exact, contiguous substring copied character-for-character from the document that contains that medicine's entry.
5. If no medicines, allergies, procedures, or warning signs are mentioned, set those fields to null.
"""


def extract_document(document_text: str) -> Document:
    """Extract structured clinical fields verbatim from discharge summary text.

    Raises LLMCallError if the API call fails or returns invalid JSON after one retry.
    """
    if not document_text or not document_text.strip():
        raise ValueError("Cannot extract from empty document text.")

    user_prompt = (
        "Extract the discharge summary below into the required JSON schema. "
        "Remember: copy verbatim, null if absent, exact contiguous source_quote for each medicine.\n\n"
        "--- DISCHARGE SUMMARY START ---\n"
        f"{document_text}\n"
        "--- DISCHARGE SUMMARY END ---"
    )

    return call_gemini_structured(
        system_instruction=EXTRACTION_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=Document,
    )


__all__ = ["extract_document", "LLMCallError"]
