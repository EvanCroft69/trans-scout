"""Phone push via ntfy. Topic and app URL come from .env (NTFY_TOPIC, APP_URL)."""
from __future__ import annotations

import logging
import os
from typing import Any, Mapping

import httpx

log = logging.getLogger(__name__)


def push(title: str, message: str, cfg: Mapping[str, Any], *, path: str = "/", priority: str = "default") -> bool:
    topic = os.environ.get("NTFY_TOPIC", "")
    if not topic:
        log.info("ntfy not configured; would send: %s - %s", title, message)
        return False
    headers = {"Title": title.encode("utf-8").decode("latin-1", "ignore"), "Priority": priority}
    app_url = os.environ.get("APP_URL", "")
    if app_url:
        headers["Click"] = app_url.rstrip("/") + path
    try:
        r = httpx.post(f"{cfg['notify']['ntfy_server'].rstrip('/')}/{topic}", content=message.encode(),
                       headers=headers, timeout=15)
        r.raise_for_status()
        return True
    except httpx.HTTPError as exc:
        log.warning("ntfy failed: %s", exc)
        return False
