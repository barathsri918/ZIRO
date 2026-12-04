"""Shared Google Gemini structured-output caller.

Why this module exists:
- Centralizes GEMINI_API_KEY and GEMINI_MODEL env lookups so model names are never hardcoded.
- Enforces temperature=0 and strict schema-constrained JSON output on every LLM call.
- Implements the "retry once at most, fail loudly without partial guessing" safety policy.
- Never logs prompts or document text to preserve patient privacy.
"""

import os
from typing import Type, TypeVar
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


class LLMCallError(RuntimeError):
    """Raised when Gemini fails or returns invalid structured JSON after at most one retry."""


def _get_client_and_model() -> tuple[genai.Client, str]:
    """Load Gemini API key and model name from environment variables."""
    load_dotenv(override=True)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL

    if not api_key:
        raise LLMCallError("Missing GEMINI_API_KEY environment variable.")

    return genai.Client(api_key=api_key), model


def call_llm_structured(
    *,
    system_instruction: str,
    user_prompt: str,
    schema: Type[T],
) -> T:
    """Call Google Gemini with temperature=0 and a strict Pydantic response_schema.

    Retries at most once on API error or JSON/schema validation failure.
    """
    client, model = _get_client_and_model()
    config = types.GenerateContentConfig(
        system_instruction=system_instruction,
        temperature=0.0,
        response_mime_type="application/json",
        response_schema=schema,
    )

    last_error: Exception | None = None
    for attempt in range(2):
        try:
            response = client.models.generate_content(
                model=model,
                contents=user_prompt,
                config=config,
            )
            raw_text = response.text or ""
            if not raw_text.strip():
                raise ValueError("Empty response from Gemini.")
            return schema.model_validate_json(raw_text)
        except (ValidationError, ValueError, Exception) as exc:
            last_error = exc
            if attempt == 0:
                continue

    raise LLMCallError(
        f"Structured extraction/generation failed after retry: {type(last_error).__name__}: {last_error}"
    ) from last_error
