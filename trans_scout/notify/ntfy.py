"""Phone push via ntfy. Topic and app URL come from .env (NTFY_TOPIC, APP_URL)."""
from __future__ import annotations

import logging
import os
from typing import Any, Mapping

import httpx

log = logging.getLogger(__name__)

_PRIORITY = {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5, "max": 5}


def push(title: str, message: str, cfg: Mapping[str, Any], *, path: str = "/", priority: str = "default") -> bool:
    topic = os.environ.get("NTFY_TOPIC", "")
    if not topic:
        log.info("ntfy not configured; would send: %s - %s", title, message)
        return False
    # JSON publishing carries UTF-8 titles (em dashes, emoji) that HTTP headers cannot.
    body: dict[str, Any] = {"topic": topic, "title": title, "message": message,
                            "priority": _PRIORITY.get(priority, 3)}
    app_url = os.environ.get("APP_URL", "")
    if app_url:
        body["click"] = app_url.rstrip("/") + path
    try:
        r = httpx.post(cfg["notify"]["ntfy_server"].rstrip("/") + "/", json=body, timeout=15)
        r.raise_for_status()
        return True
    except (httpx.HTTPError, UnicodeError) as exc:
        log.warning("ntfy failed: %s", exc)
        return False
