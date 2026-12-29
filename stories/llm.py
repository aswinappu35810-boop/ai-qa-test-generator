"""The one place that talks to Gemini."""

import logging
import time
from typing import TypeVar

from django.conf import settings
from google import genai
from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 2
BUSY_WAIT = 5  # seconds before the one retry when Gemini is overloaded
# The library's own retries sleep for as long as Google asks, which was 29 minutes once the
# free limit was reached. Without them, the user gets a message straight away.
HTTP_OPTIONS = {"timeout": 300_000, "retry_options": {"attempts": 1}}  # milliseconds

Schema = TypeVar("Schema", bound=BaseModel)


class GenerationError(Exception):
    """Carries a message that is safe to show to the user."""


class GeminiUnavailable(GenerationError):
    """Gemini could not be asked at all, so this says nothing about how good its answers are."""


def api_error_message(e: Exception) -> str:
    code = getattr(e, "status_code", None)
    if code in (401, 403):
        return "Gemini rejected the API key. Check GEMINI_API_KEY in .env."
    if code == 429:
        return "Gemini free-tier limit reached. Wait a while and try again."
    if code == 503:
        return "Gemini is busy right now. Try again in a few minutes."
    if code:
        return f"Gemini API error ({code}): {getattr(e, 'message', e)}"
    return "Could not reach the Gemini API. Check your connection."


def ask(system: str, prompt: str, schema: type[Schema], max_output_tokens: int = 16000) -> Schema:
    """Send one prompt and return the reply validated against `schema`."""
    if not settings.GEMINI_API_KEY:
        raise GenerationError("No Gemini API key found. Add GEMINI_API_KEY to .env and restart the server.")
    client = genai.Client(api_key=settings.GEMINI_API_KEY, http_options=HTTP_OPTIONS)

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            interaction = client.interactions.create(
                model=settings.GEMINI_MODEL,
                system_instruction=system,
                input=prompt,
                generation_config={"max_output_tokens": max_output_tokens},
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": schema.model_json_schema(),
                },
                store=False,  # do not keep the prompt on Google's side for later retrieval
            )
        except Exception as e:  # the SDK's HTTP error classes are not part of its public API
            if getattr(e, "status_code", None) == 503 and attempt < MAX_ATTEMPTS:
                time.sleep(BUSY_WAIT)
                continue
            logger.exception("Gemini request failed")
            raise GeminiUnavailable(api_error_message(e)) from e

        if interaction.status == "incomplete":
            raise GenerationError("Gemini's response was cut off. Try again with a smaller story.")
        if interaction.status != "completed":
            raise GenerationError(f"Gemini did not finish the request (status: {interaction.status}).")
        try:
            return schema.model_validate_json(interaction.output_text or "")
        except ValidationError:
            logger.warning("Invalid %s JSON (attempt %s)", schema.__name__, attempt, exc_info=True)

    raise GenerationError("Gemini did not return a valid answer. Try again.")
