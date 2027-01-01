"""Browser safety check for the family recipe website (site/index.html).

    python scripts/site_check.py [URL] [--local DIR]

URL defaults to $RECIPE_SITE_URL, else http://localhost:8780 (the recipe-site container on the NAS).
--local DIR takes the page files from DIR (a copy of site/) instead of the server, so a change can be
checked before it is uploaded; only the data under daily/ is then read from URL.

Recipe titles, ingredients and steps come from other people's pages and from a model, and a saved list
(?list=<key>) can hold anything its sender put in it. So the page is given records whose every field is
markup, from all four sources (recipes.js, daily.json, videos.json, the list API), and must print them as
text wherever a recipe is shown. A new spot that prints a field of a recipe belongs in hostile().

The test data exists only inside the test browser: every request to the list API is answered here, so
nothing is written to the site. Exit code 1 when a check fails.
Needs `pip install playwright` and `playwright install chromium`.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

args = sys.argv[1:]
LOCAL = None
if "--local" in args:
    at = args.index("--local")
    LOCAL = Path(args[at + 1])
    del args[at : at + 2]
    if not (LOCAL / "index.html").is_file():
        sys.exit(f"--local {LOCAL}: no index.html there. Point it at a copy of site/.")
URL = (args[0] if args else os.environ.get("RECIPE_SITE_URL", "http://localhost:8780")).rstrip("/")

RUN = "window.__ran=(window.__ran||0)+1"
# every element or attribute this leaves behind carries "hx", so it can be counted
BAIT = f'<img src=x hx onerror="{RUN}"><script hx>{RUN}</script></script>" hx onmouseover="{RUN}" x="\''
SEEN = "<img src=x hx"  # what a reader must see when the bait is printed as text
JS = f"javascript:{RUN}//https://example.com/"
KEY = "A" * 22
TODAY = date.today().isoformat()
CTYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
failures: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail != "" else ""))
    if not ok:
        failures.append(name)


def recipe(tag: str, **own) -> dict:
    b = f"{tag} {BAIT}"
    return {
        "title": b, "zh": "汤" + b, "site": b, "blurb": b, "origin": b, "serves": b, "minutes": b, "kcal": b,
        "ingredients": [b], "steps": [b], "tips": [b], "note": b, "adapted": True, "tags": [b], "rating": 4.5,
        "ratings": 9, "added": TODAY, "cuisine": "chinese", "url": f'https://example.com/{tag}"{BAIT}',
        "image": f'https://example.com/{tag}.jpg?"); position:fixed; --hx:1; x:url("{BAIT}', **own,
    }  # fmt: skip


def video(platform: str, url: str) -> dict:
    b = f"{platform} {BAIT}"  # on Bilibili and Instagram the page shows dish first and a Chinese title after it
    return recipe(platform, platform=platform, url=url, title="视频" + b, channel=b, dish=b, dish_zh=b, servings=b, seconds=61, views=5)


CURATED = [recipe("curated"), recipe("badlink1", url=JS)]
DAILY = [recipe("daily"), recipe("badlink2", url=JS)]
VIDEOS = [
    video("youtube", f'https://www.youtube.com/watch?v={quote(BAIT)}'),
    video("bilibili", f'https://www.bilibili.com/video/BV1xx"{BAIT}'),
    video("instagram", f'https://www.instagram.com/reel/abc"{BAIT}'),
]
# the list service refuses a link that is not https; the page must not depend on that
SAVED = [recipe("saved"), recipe("badlink3", url=JS, image=JS), {**VIDEOS[0], "platform": '"><b/hx>', "video": True, "url": "https://example.com/v"}]
POISON = {
    "recipes.js": ("text/javascript", "window.RECIPES = " + json.dumps(CURATED) + ";"),
    "daily/daily.json": ("application/json", json.dumps(DAILY)),
    "daily/videos.json": ("application/json", json.dumps(VIDEOS)),
}

LEFT = r"""() => ({
  ran: window.__ran || 0,
  nodes: document.querySelectorAll('[hx], [onmouseover], [onerror], img[src="x"]').length
    + [...document.querySelectorAll('[style]')].filter((e) => e.style.position || e.style.getPropertyValue('--hx')).length,
  links: [...document.querySelectorAll('[href], [src]')].map((e) => e.getAttribute('href') ?? e.getAttribute('src'))
    .filter((u) => !/^(https?:\/\/|data:image\/|#|(recipes\.js|motion\.css)$)/.test(u)).length })"""


def open_page(browser, poison: bool, query: str = ""):
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
    pg = ctx.new_page()
    errors: list[str] = []
    pg.on("pageerror", lambda e: errors.append(str(e)))

    def answer(route) -> None:
        url = route.request.url
        if not url.startswith(URL + "/"):
            return route.abort()  # photos, fonts and video players of other sites are not under test
        rel = urlsplit(url[len(URL) :]).path.lstrip("/") or "index.html"
        if rel.startswith("api/"):  # never reaches the real lists
            return route.fulfill(json={"saved": SAVED if poison else []})
        if poison and rel in POISON:
            return route.fulfill(content_type=POISON[rel][0], body=POISON[rel][1])
        if LOCAL is None:
            return route.continue_()
        f = LOCAL / rel
        if f.is_file():
            return route.fulfill(body=f.read_bytes(), content_type=CTYPES.get(f.suffix, "application/octet-stream"))
        if not rel.startswith("daily/"):
            return route.fulfill(status=404, body="")
        try:
            with urlopen(url, timeout=60) as r:
                return route.fulfill(body=r.read(), content_type=r.headers.get_content_type())
        except HTTPError as e:
            return route.fulfill(status=e.code, body="")

    pg.route("**/*", answer)
    pg.goto(f"{URL}/{query}")
    pg.wait_for_function("document.querySelectorAll('#tilesK .tile').length > 0", timeout=30000)
    pg.wait_for_timeout(300)
    return ctx, pg, errors


def hostile(browser) -> None:
    ctx, pg, errors = open_page(browser, True, f"?list={KEY}")
    shown: dict[str, bool] = {}
    left: dict[str, dict] = {}

    def look(view: str, sel: str, times: int = 1) -> None:
        pg.wait_for_timeout(250)
        shown[view] = pg.locator(sel).first.inner_text().lower().count(SEEN) >= times  # CSS prints some lines in capitals
        left[view] = pg.evaluate(LEFT)

    def dialog(view: str, title: str, times: int) -> None:
        pg.locator("#pgrid .card", has_text=title).first.locator(".cardlink").click()
        look(view, "#detail", times)
        pg.keyboard.press("Escape")

    def go(hash_: str) -> None:
        pg.evaluate("(h) => { location.hash = h; }", hash_)
        pg.wait_for_timeout(250)

    look("home, pick of the day", "#pickc", 4)
    go("#/chinese")
    look("category cards", "#pgrid", 8)
    titles = pg.locator("#pgrid .cen").all_inner_texts()
    dialog("recipe window", "curated ", 10)
    dialog("recipe window, daily", "daily ", 10)
    for p in ("youtube", "bilibili", "instagram"):
        dialog(f"{p} window", f"{p} ", 7)
    go("#/search/" + quote(BAIT, safe=""))
    look("search heading", "#ptitle")
    look("search cards", "#pgrid", 8)
    pg.evaluate("location.hash = ''")
    pg.click("#openlist")
    look("my list", "#mylist", 8)
    pg.fill("#mylist input[type=url]", 'https://example.com/"' + BAIT)
    pg.fill("#mylist input[type=text]", "typed " + BAIT)
    pg.click("#mylist .adder .btn-main")
    look("my list, typed link", "#mylist .lrec")
    kept = pg.locator("#mylist .lrec", has_text="saved ").locator("a[href]").count()

    check("every view prints the markup as text", all(shown.values()), [k for k, v in shown.items() if not v] or f"{len(shown)} views")
    check("no script ran", not any(v["ran"] for v in left.values()), max(v["ran"] for v in left.values()))
    worst = {k: {n: v[n] for n in ("nodes", "links")} for k, v in left.items() if v["nodes"] or v["links"]}
    check("no element, attribute or style made from the data", not any(v["nodes"] for v in left.values()), worst)
    check("no link that is not http or https", not any(v["links"] for v in left.values()), worst)
    check("a feed record with a javascript: link is dropped", bool(titles) and not any("badlink" in t for t in titles), len(titles))
    check("a good link in my list still works", kept == 1, kept)
    check("no script error on hostile data", not errors, errors[:3])
    ctx.close()


def real(browser) -> None:
    """The page with its real data: the guards must not cost a link, a photo or a page."""
    ctx, pg, errors = open_page(browser, False)
    tiles = pg.locator("#home .tile").count()
    dead = pg.locator("a:not([href])").count()
    pg.evaluate("location.hash = '#/chinese'")
    pg.wait_for_selector("#pgrid .card")
    cards = pg.locator("#pgrid .card").count()
    pg.locator("#pgrid .cardlink").first.click()
    links = pg.locator("#detail .dacts a[href^='https://']").count()
    pg.keyboard.press("Escape")
    pg.click("#openlist")
    lists = pg.locator("#mylist[open]").count()
    check("real data: tiles, cards, recipe links and my list", tiles > 20 and cards == 12 and links == 2 and lists == 1 and not dead,
          f"{tiles} tiles, {cards} cards, {links} links, {dead} dead")  # fmt: skip
    check("real data: no script error", not errors, errors[:3])
    ctx.close()


with sync_playwright() as p:
    b = p.chromium.launch()
    print(f"site: {URL}" + (f"  (page files from {LOCAL})" if LOCAL else ""))
    hostile(b)
    real(b)
    b.close()
print(f"\n{len(failures)} failed" if failures else "\nall passed")
sys.exit(1 if failures else 0)
