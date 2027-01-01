"""Small text helpers shared by validation, history and rendering."""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_WS = re.compile(r"\s+")

_TRACKING_PARAMS = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid", "ref", "igshid")


def normalise_title(title: str) -> str:
    """Lowercase, punctuation stripped, whitespace collapsed."""
    text = _PUNCT.sub(" ", title.lower().replace("_", " "))
    return _WS.sub(" ", text).strip()


_LOCALE = re.compile(r"[a-z]{2}[-_][a-z]{2}", re.IGNORECASE)  # en_us, en-GB
_PRINT_VIEWS = {"wprm_print"}  # WP Recipe Maker's print view of a recipe


def _page_path(path: str) -> str:
    """The path without a print-view segment or a leading locale ('/us/en_us/...', '/en-gb/...'), so the
    same recipe under another address counts as the same page. Site ids ('-r00699') are left alone."""
    parts = [p for p in path.split("/") if p and p.lower() not in _PRINT_VIEWS]
    if len(parts) > 1 and _LOCALE.fullmatch(parts[0]):
        parts = parts[1:]
    elif len(parts) > 2 and len(parts[0]) == 2 and parts[0].isalpha() and _LOCALE.fullmatch(parts[1]):
        parts = parts[2:]
    return "/" + "/".join(parts)


def normalise_url(url: str) -> str:
    """Lowercase scheme and host, drop fragment and tracking parameters, drop a trailing slash,
    a print-view segment and a leading locale."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip().lower()
    scheme = parts.scheme.lower()
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.lower().startswith(_TRACKING_PARAMS)]
    return urlunsplit((scheme, host, _page_path(parts.path), urlencode(query), ""))


def format_qty(qty: float) -> str:
    """400 -> '400', 0.5 -> '0.5', 1.25 -> '1.25'."""
    if float(qty).is_integer():
        return str(int(qty))
    text = f"{qty:.2f}".rstrip("0").rstrip(".")
    return text


def hashtag(tag: str) -> str:
    """'one pan' -> '#onepan'. Keeps letters, digits and underscores only."""
    cleaned = re.sub(r"[^\w]", "", tag.strip().lower().replace("-", " ").replace(" ", ""))
    return f"#{cleaned}" if cleaned else ""


def main_ingredient_name(item: str) -> str:
    """'chicken thigh, boneless' -> 'chicken thigh'; 'chicken thighs (boneless, skinless)' -> 'chicken thighs'."""
    head = re.sub(r"\(.*?\)", " ", item)
    head = head.split(",", 1)[0]
    return _WS.sub(" ", head).strip().lower()


def single_line(text: object) -> str:
    """Collapses every run of whitespace, including line breaks, into one space."""
    return _WS.sub(" ", "" if text is None else str(text)).strip()


def format_sgd(amount: float) -> str:
    """9.5 -> 'S$9.50', 10 -> 'S$10', 4.746 -> 'S$4.75'."""
    if float(amount).is_integer():
        return f"S${int(amount)}"
    return f"S${amount:.2f}"
