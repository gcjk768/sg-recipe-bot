import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from recipebot.history import History
from recipebot.models import Recipe
from recipebot.site_export import export_site, kitchen, safe_export
from recipebot.web import FetchResult
from tests.conftest import make_recipe

SGT = ZoneInfo("Asia/Singapore")
PAGE = '<script type="application/ld+json">{"@type":"Recipe","name":"x","image":["https://img/a.jpg"],"aggregateRating":{"ratingValue":"4.9","ratingCount":"812"}}</script>'


class FakeFetcher:
    def __init__(self):
        self.calls = []

    def fetch(self, url):
        self.calls.append(url)
        return FetchResult(url=url, final_url=url, status=200, text=PAGE)


def test_kitchen_mapping():
    assert kitchen("Chinese inspired") == "chinese"
    assert kitchen("Malaysian Chinese") == "chinese"
    assert kitchen("Malay") == "malay"
    assert kitchen("Japanese") == "japanese"
    assert kitchen("Western") == "western"
    assert kitchen("Thai") == "others"
    assert kitchen("") == "others"


def test_export_newest_first_and_images_cached(tmp_path):
    out = tmp_path / "site"
    fetcher = FakeFetcher()
    with History(tmp_path / "h.sqlite") as history:
        old = Recipe.model_validate(make_recipe(title="Old Dish", cuisine="Korean", source={"site": "a", "url": "https://a.com/old/"}))
        new = Recipe.model_validate(make_recipe(title="New Dish", cuisine="Italian", source={"site": "b", "url": "https://www.b.com/new/"}))
        history.add_sent(old, main_ingredient="tofu", run_id="r1", sent_at=datetime(2026, 10, 7, 1, tzinfo=timezone.utc))
        history.add_sent(new, main_ingredient="beef", run_id="r2", sent_at=datetime(2026, 10, 8, 17, tzinfo=timezone.utc))
        assert export_site(history, out, fetcher, SGT, now=datetime(2026, 10, 9, tzinfo=SGT)) == 2
        items = json.loads((out / "daily.json").read_text(encoding="utf-8"))
        assert [i["title"] for i in items] == ["New Dish", "Old Dish"]
        assert items[0]["cuisine"] == "italian" and items[0]["site"] == "b.com"
        assert items[0]["added"] == "2026-10-09"  # 17:00 UTC is the next day in Singapore
        assert items[0]["image"] == "https://img/a.jpg"
        assert (items[0]["rating"], items[0]["ratings"]) == (4.9, 812)
        assert items[0]["ingredients"] and all(isinstance(line, str) and line for line in items[0]["ingredients"])
        export_site(history, out, fetcher, SGT, now=datetime(2026, 10, 9, tzinfo=SGT))
        assert len(fetcher.calls) == 2  # second export reads photos from images.json


def test_export_carries_tips_the_run_note_and_an_adapted_flag(tmp_path):
    """Until 2027-01-01 the page showed none of it: 57 of 99 posts had been changed by the model, unseen."""
    with History(tmp_path / "h.sqlite") as history:
        for n, (title, note) in enumerate((("As Written", "Scaled from 4 servings to 2."),
                                           # the line after the note is the run's own detail: never on the public page
                                           ("Reworked", "Swapped the pancetta for bacon, which FairPrice stocks.\n"
                                                        "TelegramError: https://api.telegram.org/bot123:ABC/sendMessage"),
                                           ("No Note", ""))):
            row = history.start_run(f"r{n}", "high_protein", None)
            history.finish_run(row, "posted", 1, f"run r{n} [high_protein] status=posted\nposted: {title}" + (f"\nmodel notes: {note}" if note else ""))
            recipe = make_recipe(title=title, tips=["Serve with rice."], source={"site": "a", "url": f"https://a.com/{n}/"})
            history.add_sent(Recipe.model_validate(recipe), main_ingredient=None, run_id=f"r{n}", sent_at=datetime(2026, 10, 8, n, tzinfo=timezone.utc))
        export_site(history, tmp_path / "site", FakeFetcher(), SGT, now=datetime(2026, 10, 9, tzinfo=SGT))
    items = {i["title"]: i for i in json.loads((tmp_path / "site" / "daily.json").read_text(encoding="utf-8"))}
    assert items["As Written"]["tips"] == ["Serve with rice."]
    assert items["As Written"]["note"] == "Scaled from 4 servings to 2." and items["As Written"]["adapted"] is False
    assert items["Reworked"]["note"] == "Swapped the pancetta for bacon, which FairPrice stocks." and items["Reworked"]["adapted"] is True
    assert items["No Note"]["note"] == "" and items["No Note"]["adapted"] is False


def test_safe_export_never_raises(tmp_path):
    safe_export(None, tmp_path / "site", FakeFetcher(), SGT)  # broken history: logged, not raised
    safe_export(None, None, FakeFetcher(), SGT)  # turned off


def test_ingredient_lines():
    from recipebot.site_export import ingredient_lines
    r = {"ingredients": [{"item": "chicken thigh", "qty": 400, "unit": "g", "note": "sliced"}, {"item": "egg", "qty": 0.5, "unit": ""}],
         "pantry_staples": ["salt"]}
    assert ingredient_lines(r) == ["400 g chicken thigh, sliced", "0.5 egg", "salt (pantry)"]
    assert ingredient_lines({}) == []


def test_kcal():
    from recipebot.site_export import _kcal
    assert _kcal({"nutrition_per_serving": {"kcal": 420}}) == 420
    assert _kcal({"nutrition_per_serving": {"kcal": "9999"}}) is None
    assert _kcal({}) is None


def test_recipe_tags():
    from recipebot.site_export import recipe_tags
    assert recipe_tags("high_protein", {"meals": ["breakfast"]}) == ["protein", "breakfast"]
    assert recipe_tags("high_protein", {"meals": ["dinner"]}) == ["protein"]
    assert recipe_tags("soups", {"protein_per_serving_g": 31}) == ["protein"]
    assert recipe_tags("soups", {"nutrition_per_serving": {"protein_g": "12"}}) == []
    assert recipe_tags("breakfast", {}) == ["breakfast"]
    assert recipe_tags("baking_cakes", {}) == ["baking"]
    assert recipe_tags("vitamix_blender", {"meals": ["breakfast"]}) == ["vitamix"]



def test_export_leaves_out_recipes_older_than_three_months(tmp_path):
    with History(tmp_path / "h.sqlite") as history:
        for title, url, when in (("Old", "https://a.com/old/", datetime(2026, 6, 1, tzinfo=timezone.utc)),
                                 ("New", "https://a.com/new/", datetime(2026, 10, 1, tzinfo=timezone.utc))):
            history.add_sent(Recipe.model_validate(make_recipe(title=title, source={"site": "a", "url": url})), main_ingredient=None, run_id="r", sent_at=when)
        assert export_site(history, tmp_path / "site", FakeFetcher(), SGT, now=datetime(2026, 10, 9, tzinfo=SGT)) == 1
        assert [i["title"] for i in json.loads((tmp_path / "site" / "daily.json").read_text(encoding="utf-8"))] == ["New"]
