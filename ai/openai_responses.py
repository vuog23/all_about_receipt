"""Request validated structured output from the workspace's OpenAI model."""

import json
import logging
from time import monotonic
from typing import TypeVar

import httpx
from pydantic import BaseModel

Output = TypeVar("Output", bound=BaseModel)
MODEL = "gpt-6-luna"
logger = logging.getLogger(__name__)


class StructuredOutputUnavailable(Exception):
    pass


def request_json(
    output: type[Output], name: str, instructions: str, context: object, api_key: str,
    *, max_output_tokens: int, timeout: float,
    model: str = MODEL, effort: str = "none", image_url: str | None = None, max_retries: int = 0,
) -> Output:
    serialized = json.dumps(context, ensure_ascii=False, allow_nan=False)
    inputs = serialized if image_url is None else [{"role": "user", "content": [
        {"type": "input_text", "text": serialized},
        {"type": "input_image", "image_url": image_url, "detail": "high"},
    ]}]
    body = {
        "model": model,
        "instructions": instructions,
        "reasoning": {"effort": effort},
        "text": {"format": {
            "type": "json_schema", "name": name, "strict": True, "schema": output.model_json_schema(),
        }},
        "input": inputs,
        "max_output_tokens": max_output_tokens,
        "store": False,
    }
    started = monotonic()
    for attempt in range(max_retries + 1):
        try:
            response = httpx.post(
                "https://api.openai.com/v1/responses", headers={"Authorization": f"Bearer {api_key}"},
                json=body, timeout=httpx.Timeout(timeout, connect=min(timeout, 8)),
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if attempt < max_retries and (status == 429 or 500 <= status < 600):
                continue
            logger.info("OpenAI %s HTTP %d after %d retries", name, status, attempt)
            raise StructuredOutputUnavailable from None
        except httpx.TransportError as exc:
            if attempt < max_retries:
                continue
            logger.info("OpenAI %s transport %s after %d retries", name, type(exc).__name__, attempt)
            raise StructuredOutputUnavailable from None
        break
    try:
        result = response.json()
        if result["status"] == "completed":
            outputs = []
            for message in result["output"]:
                if message.get("type") != "message":
                    continue
                for content in message["content"]:
                    if content.get("type") == "refusal":
                        raise StructuredOutputUnavailable
                    if content.get("type") == "output_text":
                        outputs.append(content["text"])
            if len(outputs) == 1:
                parsed = output.model_validate_json(outputs[0])
                usage = result.get("usage") or {}
                details = usage.get("output_tokens_details") or {}
                metrics = (usage.get("input_tokens"), usage.get("output_tokens"), details.get("reasoning_tokens"))
                logger.info(
                    "OpenAI %s model=%s seconds=%.2f retries=%d tokens(input/output/reasoning)=%s", name,
                    model, monotonic() - started, attempt, tuple(n if type(n) is int else None for n in metrics),
                )
                return parsed
    except (KeyError, ValueError, TypeError, AttributeError):
        raise StructuredOutputUnavailable from None
    raise StructuredOutputUnavailable
