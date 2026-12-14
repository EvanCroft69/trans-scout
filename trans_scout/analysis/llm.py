"""Thin client for the local Ollama server. The only place that talks to a model."""
from __future__ import annotations

import base64
import json
import logging
from typing import Any, Mapping

import httpx

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


def chat_json(prompt: str, *, model: str, cfg: Mapping[str, Any], system: str = "",
              images: list[bytes] | None = None) -> dict[str, Any]:
    """Ask the model for a JSON object. Raises LLMError on transport or parse failure."""
    llm = cfg["llm"]
    msg: dict[str, Any] = {"role": "user", "content": prompt}
    if images:
        msg["images"] = [base64.b64encode(i).decode() for i in images]
    body = {
        "model": model,
        "messages": ([{"role": "system", "content": system}] if system else []) + [msg],
        "format": "json",
        "stream": False,
        "options": {"temperature": 0.1},
    }
    try:
        resp = httpx.post(f"{llm['host']}/api/chat", json=body, timeout=llm["timeout_s"])
        resp.raise_for_status()
        content = resp.json()["message"]["content"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise LLMError(f"ollama request failed: {exc}") from exc
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        log.warning("model returned non-JSON: %.200s", content)
        raise LLMError("model returned non-JSON") from exc
    if not isinstance(data, dict):
        raise LLMError("model returned JSON that is not an object")
    return data
