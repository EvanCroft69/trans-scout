"""Reads seller replies with the local model. Model output is untrusted: prices must appear in the seller's text."""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from trans_scout.analysis.llm import LLMError, chat_json
from trans_scout.negotiation.state import Intent, Question, Reply

log = logging.getLogger(__name__)
PROMPT = Path(__file__).parent.parent / "analysis" / "prompts" / "reply_v1.txt"

_SOLD = re.compile(r"\b(sold|pending|no longer available|already gone|it'?s gone)\b", re.I)
_OFF_PLATFORM = re.compile(r"\b(text me|call me|zelle|venmo|cash ?app|deposit|ship|shipping|gift card|code)\b", re.I)


def prices_in(text: str) -> list[int]:
    """Dollar amounts a seller might write: $2,500 / 2500 / 2.5k / 3k / 2 grand."""
    out: list[int] = []
    for m in re.finditer(r"\$?\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s?(k|grand)?\b", text, re.I):
        raw, unit = m.group(1).replace(",", ""), m.group(2)
        try:
            n = float(raw)
        except ValueError:
            continue
        if unit:
            n *= 1000
        if 100 <= n <= 100000:
            out.append(int(n))
    return out


def classify(seller_text: str, *, history: Sequence[tuple[str, str]], last_offer: int, title: str,
             asking: int | None, cfg: Mapping[str, Any], chat: Callable[..., dict[str, Any]] = chat_json) -> Reply:
    """history: (who, text) pairs, who in {"me","them"}. Falls back to OTHER (hand to the user) when unsure."""
    if _SOLD.search(seller_text):
        return Reply(Intent.SOLD)
    if _OFF_PLATFORM.search(seller_text):
        return Reply(Intent.OTHER)          # payment/contact tricks always go to the user
    lines = "\n".join(f"{'BUYER' if w == 'me' else 'SELLER'}: {t[:400]}" for w, t in history[-10:])
    prompt = (PROMPT.read_text().replace("{last_offer}", f"{last_offer:,}").replace("{title}", title)
              .replace("{asking}", f"{asking:,}" if asking else "unknown").replace("{history}", lines))
    try:
        data = chat(prompt, model=cfg["llm"]["text_model"], cfg=cfg)
    except LLMError as exc:
        log.warning("reply classify failed: %s", exc)
        return Reply(Intent.OTHER)
    try:
        intent = Intent(str(data.get("intent", "other")).lower())
    except ValueError:
        return Reply(Intent.OTHER)
    seen = prices_in(seller_text)
    price: int | None = None
    if data.get("price") is not None:
        try:
            price = int(float(data["price"]))
        except (TypeError, ValueError):
            price = None
        if price is not None and price not in seen:
            log.info("model price %s not in seller text; ignoring", price)
            price = None
    if intent is Intent.COUNTER:
        if price is None and len(set(seen)) == 1:
            price = seen[0]
        if price is None:
            return Reply(Intent.OTHER)      # a counter we can't read reliably goes to the user
    if intent is Intent.ACCEPT and seen and max(seen) != last_offer:
        # "ok but 2500" style: treat as a counter at the number they wrote
        return Reply(Intent.COUNTER, price=max(seen))
    question = None
    if intent is Intent.QUESTION:
        try:
            question = Question(str(data.get("question") or "other").lower())
        except ValueError:
            question = Question.OTHER
    return Reply(intent, price=price if intent is Intent.COUNTER else None, question=question)
