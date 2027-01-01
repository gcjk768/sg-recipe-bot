"""Fetching recipe pages and reading their schema.org Recipe data."""

from __future__ import annotations

import codecs
import html as htmllib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterator
from urllib.parse import urlsplit

# Cloudflare style bot checks answer 403 with a challenge page whatever the URL, so the page can
# neither be confirmed nor ruled out.
_BOT_WALL_MARKERS = ("challenge-platform", "cf_chl", "cf-chl", "captcha")


def is_bot_wall(result: "FetchResult") -> bool:
    return result.status == 403 and any(marker in result.text for marker in _BOT_WALL_MARKERS)

_LDJSON = re.compile(
    r"<script[^>]*type\s*=\s*[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_MICRODATA = re.compile(r"itemtype\s*=\s*[\"']https?://schema\.org/Recipe[\"']", re.IGNORECASE)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_DURATION = re.compile(
    r"^P(?:(?P<d>\d+)D)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?$"
)


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int | None
    text: str
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.status == 200


log = logging.getLogger(__name__)

# What a person would see on a challenge page (title + visible text). If the NAS browser still lands
# on one of these, the site is blocked for us: never worked around (the owner's scraping rule).
_BROWSER_CHALLENGE = re.compile(
    r"captcha|verify you are human|are you a robot|robot check|unusual traffic|access denied|"
    r"checking your browser|just a moment|attention required|request unsuccessful|slide to verify",
    re.IGNORECASE,
)
BROWSER_GAP_SECONDS = 3  # one page at a time, a few seconds apart
_browser_lock = threading.Lock()
_browser_last = 0.0


def browser_fetch(url: str, ws_url: str, timeout: float = 45) -> "FetchResult":
    """Loads a page in the shared Playwright Chromium on the NAS (container `playwright`, reachable on
    Docker network scrape-net). Plain browser: default user agent, no stealth, no cookies. A challenge
    page or a 403/429 there comes back as is, so the caller treats the site as blocked."""
    global _browser_last
    from playwright.sync_api import sync_playwright  # only installed in the NAS image

    with _browser_lock:
        wait = BROWSER_GAP_SECONDS - (time.monotonic() - _browser_last)
        if wait > 0:
            time.sleep(wait)
        try:
            with sync_playwright() as p:
                browser = p.chromium.connect(ws_url, timeout=timeout * 1000)
                try:
                    page = browser.new_context(locale="en-SG", timezone_id="Asia/Singapore").new_page()
                    response = page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
                    page.wait_for_timeout(2500)  # let a JS-built recipe card render
                    status = response.status if response else None
                    html, title = page.content(), page.title()
                    seen = title + "\n" + page.inner_text("body")[:3000]
                    final_url = page.url
                finally:
                    browser.close()
        except Exception as exc:  # noqa: BLE001 - the browser is a best-effort fallback
            return FetchResult(url=url, final_url=url, status=None, text="", error=f"browser: {type(exc).__name__}: {exc}")
        finally:
            _browser_last = time.monotonic()
    if _BROWSER_CHALLENGE.search(seen) or status in (403, 412, 429):
        log.info("browser fallback: %s still blocked (HTTP %s); not working around it", url, status)
        return FetchResult(url=url, final_url=final_url, status=status or 403, text=html, error=None)
    return FetchResult(url=url, final_url=final_url, status=status, text=html)


USER_AGENT = "link-checker/1.0 (+python-requests)"
"""the owner's scraping rule: the client says what it is. A generic name, no browser identity, no project or
personal name. (Until 2027-01-01 this was curl_cffi posing as Chrome, which that rule forbids.)"""
BROWSER_STATUSES = (403, 406, 412)  # refused as a script: one try in the plain NAS browser (412 is Bilibili's block)
BLOCKED_STATUSES = (403, 412, 429)  # what browser_fetch hands back when the browser is turned away too
RECENT_PAGES = 8  # pages kept in memory, about a day's posts


class Fetcher:
    """Thin wrapper around a requests style session so tests can swap in a fake."""

    def __init__(self, session: Any | None = None, *, timeout: float = 20, max_bytes: int = 2_000_000,
                 browser_ws: str | None = None):
        # A refusal or bot wall is retried once in the NAS Playwright browser when PLAYWRIGHT_WS_URL is
        # set (the owner, 2026-10-08). Tests pass a fake session and get no browser.
        self.browser_ws = browser_ws if browser_ws is not None else (None if session is not None else os.environ.get("PLAYWRIGHT_WS_URL"))
        if session is None:
            import requests

            session = requests.Session()
        self.session = session
        self.timeout = timeout
        self.max_bytes = max_bytes
        # ponytail: in memory, so a restart forgets it; a file under /data if a site must stay off for good.
        self.stopped: dict[str, FetchResult] = {}
        """Sites that answered 429 or turned the NAS browser away too: left alone for the rest of this process."""
        self.recent: dict[str, FetchResult] = {}
        """The last few pages read. One post asks for its page three times (check, rewrite, photo): one request."""

    def fetch(self, url: str) -> FetchResult:
        if url in self.recent:
            return self.recent[url]
        host = urlsplit(url).netloc.lower()
        held = self.stopped.get(host)
        if held is not None:
            return FetchResult(url=url, final_url=url, status=held.status, text=held.text)
        result = self._fetch_once(url, host)
        if result.ok:
            self.recent[url] = result
            while len(self.recent) > RECENT_PAGES:
                del self.recent[next(iter(self.recent))]  # oldest first
        return result

    def _fetch_once(self, url: str, host: str) -> FetchResult:
        result = self._fetch(url)
        browsed = None
        if self.browser_ws and (result.status in BROWSER_STATUSES or is_bot_wall(result)):
            browsed = browser_fetch(url, self.browser_ws)
            if browsed.error is None:
                log.info("browser fallback for %s: HTTP %s", url, browsed.status)
                result = browsed
            else:
                log.warning("browser fallback failed for %s: %s", url, browsed.error)
        if result.status == 429 or (browsed is result and result.status in BLOCKED_STATUSES):
            log.warning("%s answered HTTP %s%s: leaving the site alone until the next restart",
                        host, result.status, " in the NAS browser too" if browsed is result else "")
            self.stopped[host] = FetchResult(url=url, final_url=url, status=result.status, text=result.text[:20000])
        return result

    def _fetch(self, url: str) -> FetchResult:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-SG,en;q=0.9,zh;q=0.8",
        }
        try:
            response = self.session.get(url, headers=headers, timeout=self.timeout, allow_redirects=True, stream=True)
        except Exception as exc:  # requests raises many subclasses; the reason text is what matters
            return FetchResult(url=url, final_url=url, status=None, text="", error=f"{type(exc).__name__}: {exc}")
        try:
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(65536):
                if not chunk:
                    continue
                chunks.append(chunk)
                total += len(chunk)
                if total >= self.max_bytes:
                    break
            raw = b"".join(chunks)
            headers = getattr(response, "headers", None) or {}
            text = decode_body(raw, headers.get("content-type", "") or headers.get("Content-Type", ""))
            return FetchResult(
                url=url,
                final_url=getattr(response, "url", url) or url,
                status=int(response.status_code),
                text=text,
            )
        except Exception as exc:
            return FetchResult(url=url, final_url=url, status=None, text="", error=f"{type(exc).__name__}: {exc}")
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()


_CHARSET_HEADER = re.compile(r"charset\s*=\s*[\"']?([\w.:-]+)", re.IGNORECASE)
_CHARSET_META = re.compile(
    rb"<meta[^>]+charset\s*=\s*[\"']?\s*([\w.:-]+)", re.IGNORECASE
)


# Browser charset labels that Python decodes better under another name (WHATWG encoding rules).
_CHARSET_ALIASES = {
    "gb2312": "gb18030",
    "gb_2312-80": "gb18030",
    "gbk": "gb18030",
    "iso-8859-1": "cp1252",
    "iso8859-1": "cp1252",
    "latin1": "cp1252",
    "latin-1": "cp1252",
    "ascii": "cp1252",
    "us-ascii": "cp1252",
    "utf8": "utf-8",
    "big5": "big5hkscs",
    "shift_jis": "cp932",
    "shift-jis": "cp932",
    "sjis": "cp932",
    "euc-kr": "cp949",
}


# Labels that name a Python codec but never describe a web page: "undefined" is a templating bug
# seen in the wild (<meta charset="undefined">), the rest are not text encodings of HTML.
_UNUSABLE_LABELS = {"undefined", "idna", "punycode", "raw_unicode_escape", "unicode_escape", "rot13", "rot_13", "base64", "hex", "zlib", "bz2", "uu", "quopri"}


def _codec_name(label: str) -> str:
    label = label.strip().strip("\"'").lower()
    return _CHARSET_ALIASES.get(label, label)


def decode_body(raw: bytes, content_type: str = "") -> str:
    """Decodes a fetched page. A byte order mark wins; then a charset named in the Content-Type
    header, then a <meta charset> in the first 4 KB, then strict UTF-8, then UTF-8 with
    replacement. requests' ISO-8859-1 default for headerless text/* is deliberately ignored,
    because it turns every UTF-8 page (most recipe sites, all Chinese ones) into mojibake."""
    for bom, name in ((codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")):
        if raw.startswith(bom):
            return raw[len(bom):].decode(name, errors="replace")
    candidates: list[str] = []
    header = _CHARSET_HEADER.search(content_type or "")
    if header:
        candidates.append(header.group(1))
    meta = _CHARSET_META.search(raw[:4096])
    if meta:
        candidates.append(meta.group(1).decode("ascii", errors="ignore"))
    for name in candidates:
        codec = _codec_name(name)
        if codec in _UNUSABLE_LABELS:
            continue
        try:
            return raw.decode(codec, errors="replace")
        except (LookupError, ValueError):  # unknown label, or a codec that refuses to decode (UnicodeError)
            continue
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


# --- schema.org helpers ---------------------------------------------------------------


def _clean_script(body: str) -> str:
    body = body.strip()
    body = re.sub(r"^\s*<!--", "", body)
    body = re.sub(r"-->\s*$", "", body)
    body = re.sub(r"^\s*//\s*<!\[CDATA\[", "", body)
    body = re.sub(r"//\s*\]\]>\s*$", "", body)
    return body.strip()


def _is_recipe_node(node: dict) -> bool:
    kind = node.get("@type")
    if isinstance(kind, str):
        return kind == "Recipe" or kind.endswith("/Recipe")
    if isinstance(kind, list):
        return any(isinstance(k, str) and (k == "Recipe" or k.endswith("/Recipe")) for k in kind)
    return False


def _walk(node: Any) -> Iterator[dict]:
    if isinstance(node, list):
        for item in node:
            yield from _walk(item)
    elif isinstance(node, dict):
        if _is_recipe_node(node):
            yield node
        for key in ("@graph", "mainEntity", "mainEntityOfPage", "hasPart", "itemListElement", "item"):
            if key in node:
                yield from _walk(node[key])


def extract_recipe_jsonld(html: str) -> list[dict]:
    """All schema.org Recipe nodes found in ld+json script blocks."""
    found: list[dict] = []
    for match in _LDJSON.finditer(html or ""):
        body = _clean_script(match.group(1))
        if not body:
            continue
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            try:
                data = json.loads(body.replace("\n", " ").replace("\t", " "))
            except json.JSONDecodeError:
                continue
        found.extend(_walk(data))
    return found


def page_has_recipe_markup(html: str) -> bool:
    return bool(extract_recipe_jsonld(html)) or bool(_MICRODATA.search(html or ""))


def page_mentions_ingredients(html: str) -> bool:
    return "ingredient" in (html or "").lower()


def page_looks_like_recipe(html: str) -> bool:
    """Section 3: the page mentions ingredients or carries schema.org Recipe data."""
    return page_mentions_ingredients(html) or page_has_recipe_markup(html)


def page_title(html: str) -> str | None:
    match = _TITLE.search(html or "")
    if not match:
        return None
    return strip_html(match.group(1)) or None


def strip_html(text: str) -> str:
    return _WS.sub(" ", htmllib.unescape(_TAG.sub(" ", text or ""))).strip()


def is_homepage(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.path.strip("/") == "" and not parts.query


def iso_duration_to_minutes(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    match = _DURATION.match(value.strip().upper())
    if not match or value.strip().upper() == "P":
        return None
    days = int(match.group("d") or 0)
    hours = int(match.group("h") or 0)
    minutes = int(match.group("m") or 0)
    seconds = float(match.group("s") or 0)
    total = days * 1440 + hours * 60 + minutes + round(seconds / 60)
    return int(total)


def _text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return strip_html(value)
    if isinstance(value, dict):
        for key in ("text", "name", "@value"):
            if key in value and isinstance(value[key], str):
                return strip_html(value[key])
        return ""
    if isinstance(value, list):
        return ", ".join(t for t in (_text_of(v) for v in value) if t)
    return strip_html(str(value))


def _instructions(value: Any) -> list[str]:
    steps: list[str] = []
    if isinstance(value, str):
        for line in re.split(r"\n+|<br\s*/?>|</p>|</li>", value, flags=re.IGNORECASE):
            line = strip_html(line)
            if line:
                steps.append(line)
        return steps
    if isinstance(value, dict):
        kind = value.get("@type", "")
        kinds = kind if isinstance(kind, list) else [kind]
        if "HowToSection" in kinds or "ItemList" in kinds:
            name = _text_of(value.get("name"))
            if name:
                steps.append(f"[{name}]")
            steps.extend(_instructions(value.get("itemListElement")))
            return steps
        text = _text_of(value)
        if text:
            steps.append(text)
        return steps
    if isinstance(value, list):
        for item in value:
            steps.extend(_instructions(item))
    return steps


def page_rating(html: str) -> tuple[float, int] | None:
    """(stars, number of ratings) from the page's schema.org aggregateRating, or None."""
    for node in extract_recipe_jsonld(html):
        agg = node.get("aggregateRating")
        if isinstance(agg, list):
            agg = agg[0] if agg else None
        if not isinstance(agg, dict):
            continue
        try:
            value = float(str(agg.get("ratingValue")).replace(",", "."))
            count = int(float(str(agg.get("ratingCount") or agg.get("reviewCount") or 0).replace(",", "")))
            best = float(agg.get("bestRating") or 5)
        except (TypeError, ValueError):
            continue
        if best > 0 and 0 < value <= best:
            return round(value * 5 / best, 2), count
    return None


def recipe_node_title(node: dict) -> str | None:
    return _text_of(node.get("name") or node.get("headline")) or None


def recipe_node_author(node: dict) -> str | None:
    return _text_of(node.get("author")) or None


def recipe_node_to_text(node: dict) -> str:
    """Plain text summary of a schema.org Recipe node: name, author, yield, times, ingredients, steps."""
    lines: list[str] = []
    title = recipe_node_title(node)
    if title:
        lines.append(f"Name: {title}")
    author = recipe_node_author(node)
    if author:
        lines.append(f"Author: {author}")
    yield_ = _text_of(node.get("recipeYield"))
    if yield_:
        lines.append(f"Yield: {yield_}")
    times = []
    for label, key in (("Prep", "prepTime"), ("Cook", "cookTime"), ("Total", "totalTime")):
        minutes = iso_duration_to_minutes(node.get(key))
        if minutes is not None:
            times.append(f"{label} {minutes} min")
    if times:
        lines.append("Times: " + ", ".join(times))
    cuisine = _text_of(node.get("recipeCuisine"))
    if cuisine:
        lines.append(f"Cuisine: {cuisine}")
    ingredients = node.get("recipeIngredient") or node.get("ingredients") or []
    if isinstance(ingredients, str):
        ingredients = [ingredients]
    if ingredients:
        lines.append("Ingredients:")
        for item in ingredients:
            text = _text_of(item)
            if text:
                lines.append(f"- {text}")
    steps = _instructions(node.get("recipeInstructions"))
    if steps:
        lines.append("Instructions:")
        n = 0
        for step in steps:
            if step.startswith("[") and step.endswith("]"):
                lines.append(step)
                continue
            n += 1
            lines.append(f"{n}. {step}")
    return "\n".join(lines)
