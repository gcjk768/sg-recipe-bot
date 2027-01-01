import json

import pytest

from recipebot.web import (
    USER_AGENT,
    Fetcher,
    extract_recipe_jsonld,
    is_homepage,
    iso_duration_to_minutes,
    page_has_recipe_markup,
    page_looks_like_recipe,
    page_title,
    recipe_node_author,
    recipe_node_title,
    recipe_node_to_text,
)
from tests.conftest import FakeResponse, FakeSession

RECIPE_NODE = {
    "@context": "https://schema.org",
    "@type": "Recipe",
    "name": "Tomato &amp; Egg Stir Fry",
    "author": {"@type": "Person", "name": "Cook A"},
    "recipeYield": ["2", "2 servings"],
    "prepTime": "PT10M",
    "cookTime": "PT15M",
    "totalTime": "PT25M",
    "recipeCuisine": "Chinese",
    "recipeIngredient": ["3 eggs", "2 tomatoes, <b>diced</b>", "1 tsp sugar"],
    "recipeInstructions": [
        {"@type": "HowToSection", "name": "Prep", "itemListElement": [{"@type": "HowToStep", "text": "Beat the eggs."}]},
        {"@type": "HowToStep", "text": "Fry the tomatoes until soft."},
        "Fold in the eggs and serve.",
    ],
}


def _page(data, attrs=""):
    return f'<html><head><script type="application/ld+json"{attrs}>{json.dumps(data)}</script></head><body>x</body></html>'


def test_extract_direct_node():
    nodes = extract_recipe_jsonld(_page(RECIPE_NODE))
    assert len(nodes) == 1 and nodes[0]["name"] == "Tomato &amp; Egg Stir Fry"


def test_extract_from_graph_and_list_and_type_list():
    graph = {"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, {"@type": ["Recipe", "NewsArticle"], "name": "G"}]}
    assert extract_recipe_jsonld(_page(graph))[0]["name"] == "G"
    assert extract_recipe_jsonld(_page([{"@type": "Organization"}, RECIPE_NODE]))[0]["name"].startswith("Tomato")


def test_extract_tolerates_cdata_comments_and_bad_json():
    html = (
        '<script type="application/ld+json">//<![CDATA[\n' + json.dumps(RECIPE_NODE) + "\n//]]></script>"
        '<script type="application/ld+json"><!-- {"@type":"Recipe","name":"C"} --></script>'
        '<script type="application/ld+json">{broken</script>'
        "<SCRIPT TYPE='application/ld+json' class='x'>{\"@type\":\"Recipe\",\"name\":\"D\"}</SCRIPT>"
    )
    names = [n["name"] for n in extract_recipe_jsonld(html)]
    assert names == ["Tomato &amp; Egg Stir Fry", "C", "D"]


def test_markup_and_ingredient_detection():
    assert page_has_recipe_markup('<div itemscope itemtype="http://schema.org/Recipe">')
    assert not page_has_recipe_markup("<html>plain</html>")
    assert page_looks_like_recipe("<p>Ingredients: eggs</p>")
    assert page_looks_like_recipe("<p>INGREDIENT list</p>")
    assert not page_looks_like_recipe("<p>Nothing here</p>")
    assert page_title("<html><title> Hello &amp; World </title></html>") == "Hello & World"
    assert page_title("<html></html>") is None


@pytest.mark.parametrize("value,expected", [("PT25M", 25), ("PT1H30M", 90), ("P0DT0H45M", 45), ("PT90S", 2), ("PT2H", 120), ("P1D", 1440), ("nonsense", None), (None, None), ("P", None)])
def test_iso_duration(value, expected):
    assert iso_duration_to_minutes(value) == expected


def test_recipe_node_to_text():
    text = recipe_node_to_text(RECIPE_NODE)
    assert text.splitlines()[0] == "Name: Tomato & Egg Stir Fry"
    assert "Author: Cook A" in text
    assert "Yield: 2, 2 servings" in text
    assert "Times: Prep 10 min, Cook 15 min, Total 25 min" in text
    assert "Cuisine: Chinese" in text
    assert "- 2 tomatoes, diced" in text
    assert "[Prep]\n1. Beat the eggs.\n2. Fry the tomatoes until soft.\n3. Fold in the eggs and serve." in text
    assert recipe_node_title({"headline": "H"}) == "H"
    assert recipe_node_author({"author": [{"name": "A"}, {"name": "B"}]}) == "A, B"
    assert recipe_node_author({}) is None


def test_instructions_as_single_string():
    text = recipe_node_to_text({"@type": "Recipe", "name": "S", "recipeInstructions": "Step one.\nStep two."})
    assert "1. Step one.\n2. Step two." in text


@pytest.mark.parametrize("url,expected", [("https://x.com", True), ("https://x.com/", True), ("https://x.com/?q=1", False), ("https://x.com/recipes/1", False)])
def test_is_homepage(url, expected):
    assert is_homepage(url) is expected


def test_fetcher_success_and_headers():
    session = FakeSession({"https://a.com/r": FakeResponse(200, url="https://a.com/r/", body="<p>Ingredients</p>", encoding="utf-8")})
    result = Fetcher(session=session, timeout=5).fetch("https://a.com/r")
    assert result.ok and result.status == 200 and result.final_url == "https://a.com/r/" and "Ingredients" in result.text
    call = session.gets[0]
    assert call["timeout"] == 5 and call["allow_redirects"] is True and call["stream"] is True
    # the owner's scraping rule: the client says what it is. A generic name, no browser identity.
    agent = call["headers"]["User-Agent"]
    assert agent == USER_AGENT and not any(word in agent for word in ("Mozilla", "Chrome", "Safari", "recipebot"))


def test_default_session_is_plain_requests_not_a_browser_impersonation():
    session = Fetcher().session
    assert type(session).__module__.startswith("requests") and not hasattr(session, "impersonate")


def test_a_page_read_once_is_not_requested_again_but_failures_are():
    from recipebot.web import RECENT_PAGES

    pages = {f"https://a.com/{i}": FakeResponse(200, body="<p>Ingredients</p>") for i in range(RECENT_PAGES + 1)}
    session = FakeSession({**pages, "https://a.com/gone": FakeResponse(404, body="gone")})
    fetcher = Fetcher(session=session)
    assert fetcher.fetch("https://a.com/0").ok and fetcher.fetch("https://a.com/0").ok and len(session.gets) == 1
    assert fetcher.fetch("https://a.com/gone").status == 404 and fetcher.fetch("https://a.com/gone").status == 404
    assert len(session.gets) == 3  # a failure is not kept: the next ask goes out again
    for url in pages:
        fetcher.fetch(url)
    assert len(fetcher.recent) == RECENT_PAGES and "https://a.com/0" not in fetcher.recent  # the oldest page makes room


def test_fetcher_caps_bytes_and_handles_bad_encoding():
    big = FakeResponse(200, body=b"a" * 200_000, encoding="not-an-encoding")
    result = Fetcher(session=FakeSession({"u": big}), max_bytes=70_000).fetch("u")
    assert result.ok and 65536 <= len(result.text) <= 131072
    assert big.closed


def test_fetcher_errors():
    result = Fetcher(session=FakeSession({"u": TimeoutError("slow")})).fetch("u")
    assert not result.ok and result.status is None and "TimeoutError" in result.error
    result = Fetcher(session=FakeSession({})).fetch("u")
    assert not result.ok and result.status == 404 and result.error is None


def test_decode_body_prefers_header_then_meta_then_utf8():
    from recipebot.web import decode_body

    zh = "番茄炒蛋 Ingredients"
    assert decode_body(zh.encode("utf-8"), "text/html; charset=utf-8") == zh
    assert decode_body(zh.encode("gb18030"), "text/html; charset=GB18030") == zh
    meta = ('<html><head><meta charset="gbk"><title>x</title></head>' + zh).encode("gbk")
    assert zh in decode_body(meta, "text/html")
    meta2 = ('<meta http-equiv="Content-Type" content="text/html; charset=utf-8">' + zh).encode("utf-8")
    assert zh in decode_body(meta2, "")
    assert decode_body(zh.encode("utf-8"), "text/html") == zh  # no charset anywhere: utf-8, not latin-1
    assert decode_body(b"caf\xe9", "text/html") == "caf\ufffd"  # invalid utf-8 falls back to replacement
    assert decode_body(zh.encode("utf-8"), "text/html; charset=not-a-real-charset") == zh


def test_fetcher_ignores_requests_latin1_default():
    zh = "<p>番茄炒蛋</p><p>Ingredients</p>"
    response = FakeResponse(200, body=zh.encode("utf-8"), encoding="ISO-8859-1")
    response.headers = {"content-type": "text/html"}
    result = Fetcher(session=FakeSession({"u": response})).fetch("u")
    assert "番茄炒蛋" in result.text


def test_decode_body_bom_and_browser_labels():
    import codecs

    from recipebot.web import decode_body

    zh = "番茄炒蛋"
    assert decode_body(codecs.BOM_UTF8 + zh.encode("utf-8"), "text/html; charset=ISO-8859-1") == zh
    assert decode_body(zh.encode("gb18030"), 'text/html; charset="gb2312"') == zh
    assert decode_body("caf\u00e9 \u2019".encode("cp1252"), "text/html; charset=iso-8859-1") == "caf\u00e9 \u2019"
    assert decode_body(zh.encode("utf-8"), "TEXT/HTML; CHARSET=UTF8") == zh


@pytest.mark.parametrize("label", ["undefined", "idna", "base64", "rot13", "bogus-charset"])
def test_decode_body_skips_unusable_labels(label):
    from recipebot.web import decode_body

    body = f'<meta charset="{label}"><p>番茄 ingredient</p>'.encode("utf-8")
    assert "番茄 ingredient" in decode_body(body, "text/html")
    assert "番茄 ingredient" in decode_body(body, f"text/html; charset={label}")


def test_page_rating():
    from recipebot.web import page_rating
    page = lambda agg: '<script type="application/ld+json">{"@type":"Recipe","name":"x","aggregateRating":%s}</script>' % agg
    assert page_rating(page('{"ratingValue":"4.85","ratingCount":"1,234"}')) == (4.85, 1234)
    assert page_rating(page('{"ratingValue":9,"bestRating":10,"reviewCount":3}')) == (4.5, 3)
    assert page_rating(page('"none"')) is None
    assert page_rating("<html></html>") is None



def test_browser_fallback_only_on_403_and_keeps_blocked_pages_blocked(monkeypatch):
    from recipebot import web
    from tests.conftest import FakeResponse, FakeSession
    calls = []

    def fake_browser(url, ws, timeout=45):
        calls.append(url)
        if "still" in url:  # the browser also sees a challenge -> stays blocked
            return web.FetchResult(url=url, final_url=url, status=403, text="Just a moment...")
        return web.FetchResult(url=url, final_url=url, status=200, text="<p>ingredients</p>")

    monkeypatch.setattr(web, "browser_fetch", fake_browser)
    routes = {u: FakeResponse(403, body="Forbidden") for u in ("https://a.com/x", "https://b.com/still")}
    routes["https://a.com/ok"] = FakeResponse(200, body="<p>ingredients</p>")
    routes["https://c.com/refused"] = FakeResponse(406, body="Not Acceptable")  # a firewall that dislikes scripts
    f = web.Fetcher(session=FakeSession(routes), browser_ws="ws://playwright:3000/")
    assert f.fetch("https://a.com/x").status == 200
    assert f.fetch("https://b.com/still").status == 403
    assert f.fetch("https://a.com/ok").status == 200 and calls == ["https://a.com/x", "https://b.com/still"]
    assert f.fetch("https://c.com/refused").status == 200 and calls[-1] == "https://c.com/refused"
    assert web.Fetcher(session=FakeSession(routes)).browser_ws is None  # tests and the PC: no browser


def test_a_429_or_a_captcha_stops_the_site_for_this_process(monkeypatch):
    """the owner's scraping rule: stop on a captcha or a 429, also in the NAS browser. No second request."""
    from recipebot import web
    browser_calls = []

    def fake_browser(url, ws, timeout=45):
        browser_calls.append(url)
        return web.FetchResult(url=url, final_url=url, status=403, text="<title>Just a moment...</title> cf_chl")

    monkeypatch.setattr(web, "browser_fetch", fake_browser)
    session = FakeSession({
        "https://limited.com/a": FakeResponse(429, body="slow down"), "https://limited.com/b": FakeResponse(200, body="<p>ingredients</p>"),
        "https://walled.com/a": FakeResponse(403, body="Forbidden"), "https://walled.com/b": FakeResponse(200, body="<p>ingredients</p>"),
        "https://fine.com/a": FakeResponse(200, body="<p>ingredients</p>"),
    })
    f = web.Fetcher(session=session, browser_ws="ws://playwright:3000/")
    assert f.fetch("https://limited.com/a").status == 429 and browser_calls == []  # a 429 is never retried in the browser
    assert f.fetch("https://limited.com/b").status == 429  # the site is left alone, whatever the page
    first = f.fetch("https://walled.com/a")
    again = f.fetch("https://walled.com/b")
    assert first.status == again.status == 403 and web.is_bot_wall(again) and browser_calls == ["https://walled.com/a"]
    assert [g["url"] for g in session.gets] == ["https://limited.com/a", "https://walled.com/a"]
    assert f.fetch("https://fine.com/a").ok  # other sites are untouched


def test_browser_challenge_words():
    from recipebot.web import _BROWSER_CHALLENGE
    assert _BROWSER_CHALLENGE.search("Just a moment...") and _BROWSER_CHALLENGE.search("Please verify you are human")
    assert not _BROWSER_CHALLENGE.search("Tomato Egg Stir Fry - ingredients and steps")
