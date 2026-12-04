"""Shared LLM structured-output caller (Groq or Google Gemini).

Why this module exists:
- Centralizes GROQ_API_KEY / GEMINI_API_KEY and model env lookups so model names are never hardcoded.
- Uses Groq (openai/gpt-oss-120b by default) when GROQ_API_KEY is set, otherwise Google Gemini.
- Enforces temperature=0 and strict Pydantic JSON validation on every LLM call.
- Implements the "retry once at most, fail loudly without partial guessing" safety policy.
- Never logs prompts or document text to preserve patient privacy.
"""

import json
import os
from typing import Type, TypeVar
from dotenv import load_dotenv
from google import genai
from google.genai import types
from groq import Groq
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"


class LLMCallError(RuntimeError):
    """Raised when the LLM fails or returns invalid structured JSON after at most one retry."""


def _get_client_and_model() -> tuple[genai.Client, str]:
    """Load Gemini API key and model name from environment variables."""
    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL

    if not api_key:
        raise LLMCallError("Missing GEMINI_API_KEY environment variable.")

    return genai.Client(api_key=api_key), model


def _call_groq_structured(
    *,
    api_key: str,
    model: str,
    system_instruction: str,
    user_prompt: str,
    schema: Type[T],
) -> T:
    """Call Groq chat completions with JSON output and validate against Pydantic schema."""
    client = Groq(api_key=api_key)
    schema_json = json.dumps(schema.model_json_schema(), indent=2)
    full_system = (
        f"{system_instruction}\n\n"
        "Return ONLY a valid JSON object matching this exact JSON Schema (no markdown fences, no extra text):\n"
        f"{schema_json}"
    )

    last_error: Exception | None = None
    for attempt in range(2):
        try:
            completion = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": full_system},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0,
                max_completion_tokens=4096,
                top_p=1,
                reasoning_effort="medium",
                response_format={"type": "json_object"},
                stream=False,
                stop=None,
            )
            raw_text = (completion.choices[0].message.content or "").strip()
            if not raw_text:
                raise ValueError("Empty response from Groq.")
            return schema.model_validate_json(raw_text)
        except (ValidationError, ValueError, Exception) as exc:
            last_error = exc
            if attempt == 0:
                continue

    raise LLMCallError(
        f"Structured extraction/generation failed after retry: {type(last_error).__name__}: {last_error}"
    ) from last_error


def call_llm_structured(
    *,
    system_instruction: str,
    user_prompt: str,
    schema: Type[T],
) -> T:
    """Call Groq (if GROQ_API_KEY is set) or Google Gemini with temperature=0 and strict Pydantic validation.

    Retries at most once on API error or JSON/schema validation failure.
    """
    if not os.getenv("GEMINI_API_KEY") and not os.getenv("GROQ_API_KEY"):
        load_dotenv()
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not groq_key and gemini_key.startswith("gsk_"):
        groq_key = gemini_key
    if groq_key:
        groq_model = os.getenv("GROQ_MODEL", "").strip()
        if not groq_model:
            gm = os.getenv("GEMINI_MODEL", "").strip()
            groq_model = gm if (gm and not gm.startswith("gemini")) else DEFAULT_GROQ_MODEL
        return _call_groq_structured(
            api_key=groq_key,
            model=groq_model,
            system_instruction=system_instruction,
            user_prompt=user_prompt,
            schema=schema,
        )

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
