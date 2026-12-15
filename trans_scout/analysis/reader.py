"""Turns a listing (text + photos) into an Analysis using the local models."""
from __future__ import annotations

from trans_scout.photos import real as real_photos

import logging
import re
from pathlib import Path
from typing import Any, Callable, Mapping

import httpx

from trans_scout.analysis.llm import LLMError, chat_json
from trans_scout.models import Analysis, Listing, Verdict

log = logging.getLogger(__name__)
PROMPTS = Path(__file__).parent / "prompts"
VERSION = "reader_v1+vision_v1"   # photos_graded added without a version bump: old rows default to 0

ChatFn = Callable[..., dict[str, Any]]


def _verdict(value: Any) -> Verdict:
    try:
        return Verdict(str(value).lower())
    except ValueError:
        return Verdict.MAYBE if value else Verdict.NO


def _num(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def parse_reader(data: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the reader model's JSON into Analysis fields (untrusted model output)."""
    speeds = data.get("trans_speeds")
    title = str(data.get("title_status") or "unknown").lower()
    return {
        "is_parts": bool(data.get("is_parts")),
        "trans_failure": _verdict(data.get("trans_failure", "no")),
        "afm_failure": _verdict(data.get("afm_failure", "no")),
        "confidence": max(0.0, min(1.0, _num(data.get("confidence")) or 0.0)),
        "symptoms": tuple(str(s)[:120] for s in (data.get("symptoms") or [])[:8]),
        "engine_damage": bool(data.get("engine_damage")),
        "other_damage": bool(data.get("other_damage")),
        "already_fixed": bool(data.get("already_fixed")),
        "title_status": title if title in {"clean", "rebuilt", "salvage"} else "unknown",
        "engine_liters": _num(data.get("engine_liters")),
        "trans_speeds": speeds if speeds in (4, 6) else None,
        "trim": (str(data["trim"])[:30] if data.get("trim") else None),
        "summary": str(data.get("summary") or "")[:240],
    }


def parse_vision(data: Mapping[str, Any]) -> dict[str, Any]:
    grade = str(data.get("grade") or "C").upper()
    return {
        "grade": grade if grade in {"A", "B", "C", "D"} else "C",
        "major_damage": bool(data.get("major_damage")),
        "trim_badge": (str(data["trim_badges"])[:30] if data.get("trim_badges") else None),
        "visible_damage": tuple(str(s)[:80] for s in (data.get("visible_damage") or [])[:8]),
        "drive": data.get("drive") if data.get("drive") in ("4WD", "2WD") else None,
        "cab": data.get("cab") if data.get("cab") in ("regular", "extended", "crew") else None,
    }


def grade_photos(listing: Listing, fields: dict[str, Any], cfg: Mapping[str, Any], *, chat: ChatFn = chat_json,
                 fetch_photos: Callable[[tuple[str, ...]], list[bytes]] | None = None) -> dict[str, Any]:
    """Grade the listing photos (condition after repair). Returns updated Analysis fields; photos_graded stays 0
    if no photo could be fetched or the model failed."""
    urls = tuple(real_photos(listing.photos))
    photos = (fetch_photos or _fetch_photos)(urls[:max(1, cfg["llm"].get("vision_photos", 4))])
    if not photos:
        return fields
    try:
        vprompt = fill((PROMPTS / "vision_v1.txt").read_text(), title=listing.title)
        v = parse_vision(chat(vprompt, model=cfg["llm"]["vision_model"], cfg=cfg, images=photos))
    except LLMError as exc:
        log.warning("vision failed for %s: %s", listing.url, exc)
        return fields
    return {**fields, "grade": v["grade"], "other_damage": fields.get("other_damage", False) or v["major_damage"],
            "trim": fields.get("trim") or v["trim_badge"], "photos_graded": len(photos),
            "visible_damage": v["visible_damage"], "drive": v["drive"], "cab": v["cab"]}


def fill(template: str, **values: Any) -> str:
    """Replace {name} placeholders without touching the JSON braces in the prompt."""
    for key, value in values.items():
        template = template.replace("{" + key + "}", "" if value is None else str(value))
    return template


def _fetch_photos(urls: tuple[str, ...], max_photos: int = 4) -> list[bytes]:
    out: list[bytes] = []
    for url in urls[:max_photos]:
        try:
            r = httpx.get(url, timeout=20, follow_redirects=True)
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                out.append(r.content)
        except httpx.HTTPError as exc:
            log.info("photo fetch failed %s: %s", url, exc)
    return out


def analyze(listing: Listing, cfg: Mapping[str, Any], *, chat: ChatFn = chat_json,
            fetch_photos: Callable[[tuple[str, ...]], list[bytes]] = _fetch_photos) -> tuple[Analysis, bool]:
    """Returns (analysis, is_parts). Vision runs only when the text suggests a failure."""
    prompt = fill((PROMPTS / "reader_v1.txt").read_text(),
        title=listing.title, price=listing.price, year=listing.year, mileage=listing.mileage,
        engine=listing.engine or "", title_status=listing.title_status or "",
        description=(listing.description or "")[:4000],
    )
    fields = parse_reader(chat(prompt, model=cfg["llm"]["text_model"], cfg=cfg))
    is_parts = fields.pop("is_parts")
    failed = fields["trans_failure"] != Verdict.NO or fields["afm_failure"] != Verdict.NO

    if failed and not is_parts and real_photos(listing.photos):
        fields = grade_photos(listing, fields, cfg, chat=chat, fetch_photos=fetch_photos)
    if listing.title_status and fields["title_status"] == "unknown":
        fields["title_status"] = listing.title_status
    return Analysis(**fields), is_parts


FAMILY_VERSION = "family_v1+vision_v1"


def parse_family(data: Mapping[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    """Validate the family reader's JSON (untrusted model output) into Analysis fields."""
    raw = data.get("failures") if isinstance(data.get("failures"), Mapping) else {}
    failed = tuple(k for k in keys if _verdict(raw.get(k, "no")) is not Verdict.NO)
    sure = tuple(k for k in keys if _verdict(raw.get(k, "no")) is Verdict.YES)
    title = str(data.get("title_status") or "unknown").lower()
    return {
        "is_parts": bool(data.get("is_parts")),
        "failures": failed,
        "failures_yes": sure,
        "confidence": max(0.0, min(1.0, _num(data.get("confidence")) or 0.0)),
        "symptoms": tuple(str(s)[:120] for s in (data.get("symptoms") or [])[:8]),
        "engine_damage": bool(data.get("engine_damage")),
        "other_damage": bool(data.get("other_damage")),
        "already_fixed": bool(data.get("already_fixed")),
        "title_status": title if title in {"clean", "rebuilt", "salvage"} else "unknown",
        "engine_liters": _num(data.get("engine_liters")),
        "trim": (str(data["trim"])[:30] if data.get("trim") else None),
        "summary": str(data.get("summary") or "")[:240],
    }


def analyze_family(listing: Listing, family: Any, cfg: Mapping[str, Any], *, chat: ChatFn = chat_json,
                   fetch_photos: Callable[[tuple[str, ...]], list[bytes]] = _fetch_photos) -> tuple[Analysis, bool]:
    """Like analyze(), with the family's own failure list. Vision runs only when a failure is described."""
    failure_list = "\n".join(f'- "{f.key}": {f.label}. Clues: {f.clues}' for f in family.failures)
    prompt = fill((PROMPTS / "family_v1.txt").read_text(),
        family=family.label, failure_list=failure_list,
        title=listing.title, price=listing.price, year=listing.year, mileage=listing.mileage,
        engine=listing.engine or "", title_status=listing.title_status or "",
        description=(listing.description or "")[:4000],
    )
    fields = parse_family(chat(prompt, model=cfg["llm"]["text_model"], cfg=cfg),
                          tuple(f.key for f in family.failures))
    is_parts = fields.pop("is_parts")
    fields["family"] = family.key
    if fields["failures"] and not is_parts and real_photos(listing.photos):
        fields = grade_photos(listing, fields, cfg, chat=chat, fetch_photos=fetch_photos)
    if listing.title_status and fields["title_status"] == "unknown":
        fields["title_status"] = listing.title_status
    return Analysis(**fields), is_parts


VERIFY_VERSION = "verify_v2"
_MUST_BE_TRUE = {"whole_vehicle": "not a whole vehicle for sale", "describes_failure": "the failure isn't clearly described"}
_MUST_BE_FALSE = {"contradicts_vehicle": "listing contradicts the vehicle", "already_repaired": "already repaired",
                  "no_title": "no title", "flood_fire_or_frame": "flood, fire, frame or wreck damage",
                  "missing_major_parts": "major parts missing", "second_major_failure": "a second major failure"}


def parse_verify(data: Mapping[str, Any]) -> tuple[bool, tuple[str, ...]]:
    """(passed, notes) from the strict second read (untrusted model output). A missing answer never passes."""
    notes = [msg for key, msg in _MUST_BE_TRUE.items() if data.get(key) is not True]
    notes += [msg for key, msg in _MUST_BE_FALSE.items() if data.get(key) is not False]
    reason = str(data.get("reason") or "")[:200]
    return not notes, tuple(([reason] if reason else []) + notes)


NO_TITLE = re.compile(r"\b(no title|lost title|without (?:a )?title|bill of sale|title (?:is )?missing|"
                      r"(?:don'?t|do not) have (?:the |a )?title|needs? (?:a )?title|title pending|no pink slip)\b",
                      re.I)


def guard_verify(result: tuple[bool, tuple[str, ...]], listing: Listing) -> tuple[bool, tuple[str, ...]]:
    """The local model invents 'no title' when an ad doesn't mention the title: keep it only if the ad says so."""
    passed, notes = result
    if "no title" in notes and not NO_TITLE.search(f"{listing.title} {listing.description}"):
        notes = tuple(n for n in notes if n != "no title")
        passed = not any(n in _MUST_BE_TRUE.values() or n in _MUST_BE_FALSE.values() for n in notes)
    return passed, notes


def verify_lead(listing: Listing, vehicle: str, failures: str, cfg: Mapping[str, Any], *,
                chat: ChatFn = chat_json) -> tuple[bool, tuple[str, ...]]:
    """Strict second read of a lead before it can be featured or offered on."""
    prompt = fill((PROMPTS / "verify_v2.txt").read_text(),
        vehicle=vehicle, failures=failures,
        title=listing.title, price=listing.price, year=listing.year, mileage=listing.mileage,
        engine=listing.engine or "", title_status=listing.title_status or "",
        description=(listing.description or "")[:4000],
    )
    return guard_verify(parse_verify(chat(prompt, model=cfg["llm"]["text_model"], cfg=cfg)), listing)
