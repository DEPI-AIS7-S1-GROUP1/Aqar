"""LLM wrapper for Gemini, OpenAI and Groq, all through the OpenAI-compatible client.

LLM_PROVIDER picks the provider: gemini (the default when it is empty), openai or groq.
Each provider reads its own key and model: GEMINI_API_KEY / GEMINI_MODEL,
OPENAI_API_KEY / OPENAI_MODEL (optional OPENAI_BASE_URL), GROQ_API_KEY / GROQ_MODEL.

Return shape of chat():
{
    "content": str | None,
    "tool_calls": [{"name": str, "arguments": dict}],
    "provider": str,
    "model": str,
    "duration_s": float,
}
"""

import json
import logging
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from typing import Any

import openai
from openai import OpenAI

logger = logging.getLogger(__name__)

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"

# gemini-2.0-flash was shut down on 1 June 2026. GEMINI_MODEL overrides this default.
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash"
DEFAULT_GROQ_MODEL = "llama-3.3-70b-versatile"
# Used when OPENAI_MODEL is empty. Set OPENAI_MODEL to the model you want to compare.
DEFAULT_OPENAI_MODEL = "gpt-4.1-mini"
PROVIDERS = ("gemini", "openai", "groq")


class _CallCounter:
    count = 0


_CALLS: ContextVar[_CallCounter | None] = ContextVar("llm_call_counter", default=None)


@contextmanager
def count_calls() -> Iterator[_CallCounter]:
    """Count chat() calls made inside the block (the per-turn timing log uses it)."""
    counter = _CallCounter()
    token = _CALLS.set(counter)
    try:
        yield counter
    finally:
        _CALLS.reset(token)


class LLMError(Exception):
    """Base exception for LLM wrapper failures."""


class LLMRateLimitError(LLMError):
    """Raised immediately when the provider returns HTTP 429 rate limit."""


def _get_provider_config() -> tuple[str, str, str | None, str]:
    """Retrieve and validate provider configuration from environment variables.

    Returns:
        tuple of (provider, api_key, base_url, model). base_url None = OpenAI's own.
    """
    provider = (os.getenv("LLM_PROVIDER") or "gemini").strip().lower()
    if provider not in PROVIDERS:
        raise LLMError(
            f"Unsupported LLM_PROVIDER: {provider!r}. Must be one of {', '.join(PROVIDERS)}."
        )

    if provider == "gemini":
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise LLMError("GEMINI_API_KEY environment variable is not set.")
        return provider, api_key, GEMINI_BASE_URL, os.getenv("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
    if provider == "openai":
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise LLMError("OPENAI_API_KEY environment variable is not set.")
        base_url = os.getenv("OPENAI_BASE_URL") or None
        return provider, api_key, base_url, os.getenv("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise LLMError("GROQ_API_KEY environment variable is not set.")
    return provider, api_key, GROQ_BASE_URL, os.getenv("GROQ_MODEL") or DEFAULT_GROQ_MODEL


@lru_cache(maxsize=4)
def _client(api_key: str, base_url: str | None) -> OpenAI:
    """One client per provider: reuses its HTTP connection pool across turns."""
    return OpenAI(api_key=api_key, base_url=base_url, timeout=20.0, max_retries=0)


def _complete(client: OpenAI, kwargs: dict[str, Any]) -> Any:
    return client.chat.completions.create(**kwargs)


def chat(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    response_format: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Send a chat completion request to the active LLM provider.

    Args:
        messages: List of chat messages in OpenAI format.
        tools: Optional list of tool definitions.
        response_format: Optional response format (e.g. {"type": "json_object"}).

    Returns:
        Dict conforming to the documented return shape.
    """
    provider, api_key, base_url, model = _get_provider_config()
    counter = _CALLS.get()
    if counter is not None:
        counter.count += 1
    client = _client(api_key, base_url)

    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
    }
    if tools is not None:
        kwargs["tools"] = tools
    if response_format is not None:
        kwargs["response_format"] = response_format

    retry_delays = [1.0, 2.0]
    max_attempts = len(retry_delays) + 1
    last_err: Exception | None = None

    start_time = time.perf_counter()

    for attempt in range(max_attempts):
        attempt_start = time.perf_counter()
        try:
            response = _complete(client, kwargs)
            duration_s = round(time.perf_counter() - start_time, 4)
            logger.info(
                "provider=%s model=%s duration_s=%.3f status=success",
                provider,
                model,
                duration_s,
            )

            choice = response.choices[0]
            raw_tool_calls = choice.message.tool_calls or []
            parsed_tool_calls = []

            for tc in raw_tool_calls:
                arguments_raw = tc.function.arguments
                if isinstance(arguments_raw, str):
                    try:
                        arguments_dict = json.loads(arguments_raw)
                    except json.JSONDecodeError as err:
                        raise LLMError(
                            f"Failed to parse tool call arguments as JSON: {err}"
                        ) from err
                elif isinstance(arguments_raw, dict):
                    arguments_dict = arguments_raw
                else:
                    arguments_dict = {}

                parsed_tool_calls.append(
                    {
                        "name": tc.function.name,
                        "arguments": arguments_dict,
                    }
                )

            return {
                "content": choice.message.content,
                "tool_calls": parsed_tool_calls,
                "provider": provider,
                "model": model,
                "duration_s": duration_s,
            }

        except openai.RateLimitError as err:
            duration_s = round(time.perf_counter() - start_time, 4)
            logger.error(
                "provider=%s model=%s duration_s=%.3f status=rate_limit",
                provider,
                model,
                duration_s,
            )
            raise LLMRateLimitError(str(err)) from err

        except openai.APIStatusError as err:
            if err.status_code == 429:
                duration_s = round(time.perf_counter() - start_time, 4)
                logger.error(
                    "provider=%s model=%s duration_s=%.3f status=rate_limit",
                    provider,
                    model,
                    duration_s,
                )
                raise LLMRateLimitError(str(err)) from err

            # Retry on 5xx errors
            if err.status_code and err.status_code >= 500:
                last_err = err
                if attempt < len(retry_delays):
                    delay = retry_delays[attempt]
                    duration_s = round(time.perf_counter() - attempt_start, 4)
                    logger.warning(
                        "provider=%s model=%s duration_s=%.3f status=retry_%d",
                        provider,
                        model,
                        duration_s,
                        attempt + 1,
                    )
                    time.sleep(delay)
                    continue
            # Non-retryable API status error (e.g. 400, 401)
            duration_s = round(time.perf_counter() - start_time, 4)
            logger.error(
                "provider=%s model=%s duration_s=%.3f status=error",
                provider,
                model,
                duration_s,
            )
            raise LLMError(str(err)) from err

        except (openai.APITimeoutError, openai.APIConnectionError) as err:
            last_err = err
            if attempt < len(retry_delays):
                delay = retry_delays[attempt]
                duration_s = round(time.perf_counter() - attempt_start, 4)
                logger.warning(
                    "provider=%s model=%s duration_s=%.3f status=retry_%d",
                    provider,
                    model,
                    duration_s,
                    attempt + 1,
                )
                time.sleep(delay)
                continue

        except Exception as err:
            duration_s = round(time.perf_counter() - start_time, 4)
            logger.error(
                "provider=%s model=%s duration_s=%.3f status=error",
                provider,
                model,
                duration_s,
            )
            raise LLMError(str(err)) from err

    duration_s = round(time.perf_counter() - start_time, 4)
    logger.error(
        "provider=%s model=%s duration_s=%.3f status=error",
        provider,
        model,
        duration_s,
    )
    raise LLMError(f"Request failed after retries: {last_err}") from last_err
