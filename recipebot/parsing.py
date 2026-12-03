"""Turns the model's reply text into a ModelReply, or raises ParseFailure with a message
that the pipeline feeds back to the model under PREVIOUS ATTEMPT FAILED:."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from recipebot.models import ModelReply

_MAX_SCAN_POSITIONS = 50
# A real reply nests about 5 levels (reply > recipes > recipe > ingredients > ingredient). Our own limit, because
# how deep json.loads goes before it raises RecursionError depends on the Python version (3.12.15 parses 5,000).
_MAX_DEPTH = 32

ALLOWED_TOP_LEVEL = ({"run", "recipes"}, {"error", "run", "recipes"})


class ParseFailure(Exception):
    """The reply is not the JSON object the contract describes."""


@dataclass
class Parsed:
    reply: ModelReply
    warnings: list[str] = field(default_factory=list)


def strip_fences(text: str) -> str | None:
    """The body of a ```json ... ``` block, or None when the text is not fenced.
    Plain slicing, no regex, so a huge or unclosed fence cannot make parsing slow."""
    if not text.startswith("```"):
        return None
    body = text[3:]
    tag = re.match(r"[A-Za-z]*", body)
    if tag:
        body = body[tag.end():]
    body = body.strip()
    if body.endswith("```"):
        body = body[:-3]
    return body.strip()


def _loads(text: str) -> Any:
    """json.loads with Infinity and NaN read as null, so an absurd estimate cannot overflow later."""
    return json.loads(text, parse_constant=lambda _token: None)


def _try_load(text: str) -> dict | None:
    try:
        obj = _loads(text)
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def extract_json_object(text: str, extra_candidates: list[str] | None = None) -> tuple[dict, bool]:
    """Returns (object, was_lenient). Strict first, then progressively more forgiving."""
    if text is None:
        raise ParseFailure("The reply was empty. Return one JSON object and nothing else.")
    stripped = text.strip()
    if not stripped:
        raise ParseFailure("The reply was empty. Return one JSON object and nothing else.")

    obj = _try_load(stripped)
    if obj is not None:
        return obj, False

    strict_error: str | None = None
    try:
        _loads(stripped)
    except json.JSONDecodeError as exc:
        strict_error = f"{exc.msg} at line {exc.lineno} column {exc.colno}"
    except RecursionError:
        strict_error = "JSON nested too deeply"
    except (TypeError, ValueError) as exc:
        strict_error = str(exc)

    candidates: list[str] = []
    unfenced = strip_fences(stripped)
    if unfenced is not None:
        candidates.append(unfenced)
    for extra in extra_candidates or []:
        if extra and extra.strip():
            candidates.append(extra.strip())
    for candidate in candidates:
        obj = _try_load(candidate)
        if obj is not None:
            return obj, True

    decoder = json.JSONDecoder(parse_constant=lambda _token: None)
    positions = [m.start() for m in re.finditer(r"\{", stripped)][:_MAX_SCAN_POSITIONS]
    for pos in positions:
        try:
            obj, _end = decoder.raw_decode(stripped, pos)
        except (json.JSONDecodeError, RecursionError):
            continue
        if isinstance(obj, dict) and ("run" in obj or "recipes" in obj or "error" in obj):
            return obj, True

    raise ParseFailure(
        f"JSON parse error: {strict_error or 'no JSON object found'}. "
        "The reply must be exactly one JSON object with the keys run and recipes "
        "(or error, run and recipes), with no markdown fences and no text before or after it."
    )


def check_top_level_keys(obj: dict[str, Any]) -> None:
    keys = set(obj.keys())
    if keys not in ALLOWED_TOP_LEVEL:
        raise ParseFailure(
            f"Top level keys were {sorted(keys)}. They must be exactly run and recipes, "
            "or error, run and recipes."
        )


def _too_deep(obj: Any) -> bool:
    """True when obj nests more than _MAX_DEPTH levels. Level by level, no recursion, stops at the limit."""
    level = [obj]
    for _ in range(_MAX_DEPTH):
        level = [c for v in level if isinstance(v, (dict, list)) for c in (v.values() if isinstance(v, dict) else v)]
        if not level:
            return False
    return True


def parse_reply(text: str, extra_candidates: list[str] | None = None) -> Parsed:
    obj, lenient = extract_json_object(text, extra_candidates)
    if _too_deep(obj):
        raise ParseFailure(f"JSON nested too deeply (more than {_MAX_DEPTH} levels). Return the plain run and recipes object.")
    warnings: list[str] = []
    if lenient:
        warnings.append("reply was not bare JSON; the object was extracted leniently")
    check_top_level_keys(obj)
    try:
        reply = ModelReply.model_validate(obj)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:5])
        raise ParseFailure(f"The run object or recipes list is malformed: {problems}") from None
    if reply.is_error and reply.recipes:
        warnings.append("error object also carried recipes; they are ignored")
    return Parsed(reply=reply, warnings=warnings)
