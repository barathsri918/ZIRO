"""Shared Groq structured-output caller.

Why this module exists:
- Centralizes GROQ_API_KEY and GROQ_MODEL env lookups so model names are never hardcoded.
- Enforces temperature=0 and strict schema-constrained JSON output on every LLM call.
- Implements the "retry once at most, fail loudly without partial guessing" safety policy.
- Never logs prompts or document text to preserve patient privacy.
"""

import os
from typing import Any, Type, TypeVar
from dotenv import load_dotenv
from groq import Groq
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class LLMCallError(RuntimeError):
    """Raised when Groq fails or returns invalid structured JSON after at most one retry."""


def _get_client_and_model() -> tuple[Groq, str]:
    """Load API key and model name from environment variables."""
    load_dotenv()
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    model = os.getenv("GROQ_MODEL", "").strip()

    if not api_key:
        raise LLMCallError("Missing GROQ_API_KEY environment variable.")
    if not model:
        raise LLMCallError("Missing GROQ_MODEL environment variable.")

    return Groq(api_key=api_key), model


def _enforce_strict_schema(node: Any) -> Any:
    """Recursively add additionalProperties=False and full required lists for strict JSON schema."""
    if isinstance(node, dict):
        if node.get("type") == "object" or "properties" in node:
            props = node.get("properties", {})
            node["additionalProperties"] = False
            node["required"] = list(props.keys())
        for value in node.values():
            _enforce_strict_schema(value)
    elif isinstance(node, list):
        for item in node:
            _enforce_strict_schema(item)
    return node


def _to_strict_json_schema(schema: Type[BaseModel]) -> dict[str, Any]:
    """Build a strict-mode JSON schema dict from a Pydantic v2 model."""
    return _enforce_strict_schema(schema.model_json_schema())


def call_llm_structured(
    *,
    system_instruction: str,
    user_prompt: str,
    schema: Type[T],
) -> T:
    """Call Groq with temperature=0 and a strict Pydantic JSON response_schema.

    Retries at most once on API error or JSON/schema validation failure.
    """
    client, model = _get_client_and_model()
    strict_schema = _to_strict_json_schema(schema)

    last_error: Exception | None = None
    for attempt in range(2):
        try:
            response = client.chat.completions.create(
                model=model,
                temperature=0.0,
                messages=[
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": user_prompt},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": {
                        "name": schema.__name__,
                        "strict": True,
                        "schema": strict_schema,
                    },
                },
            )
            raw_text = response.choices[0].message.content or ""
            if not raw_text.strip():
                raise ValueError("Empty response from Groq.")
            return schema.model_validate_json(raw_text)
        except (ValidationError, ValueError, Exception) as exc:
            last_error = exc
            if attempt == 0:
                continue

    raise LLMCallError(
        f"Structured extraction/generation failed after retry: {type(last_error).__name__}: {last_error}"
    ) from last_error
