import json
from datetime import date, timedelta

import pytest

from recipebot.rotation import DEFAULT_WEEKS, Rotation, RotationError


def test_default_rotation_is_all_high_protein():
    rotation = Rotation.default(date(2026, 9, 28))  # a Monday
    assert len(DEFAULT_WEEKS) == 1 and len(DEFAULT_WEEKS[0]) == 7
    for i in range(21):
        item = rotation.for_date(date(2026, 9, 28) + timedelta(days=i))
        assert item.slot.category == "high_protein" and item.week == "A"


def test_epoch_is_aligned_to_its_monday_and_dates_before_epoch_work():
    rotation = Rotation.default(date(2026, 9, 30))  # a Wednesday
    assert rotation.for_date(date(2026, 9, 28)).slot.category == "high_protein"
    assert rotation.for_date(date(2026, 9, 14)).slot.category == "high_protein"


def test_upcoming_lists_consecutive_days():
    items = Rotation.default(date(2026, 9, 28)).upcoming(date(2026, 9, 28), 3)
    assert [i.slot.category for i in items] == ["high_protein"] * 3


def test_load_json_with_weeks_overrides_and_epoch(tmp_path):
    path = tmp_path / "rotation.json"
    path.write_text(json.dumps({
        "epoch": "2026-10-05",
        "weeks": [["high_protein"] * 3 + [{"category": "high_protein", "theme": "leftover rice"}] + ["high_protein"] * 3],
        "overrides": {"2026-10-08": {"category": "high_protein", "theme": "prawns"}},
    }))
    rotation = Rotation.load(path, date(2026, 9, 28))
    assert rotation.epoch == date(2026, 10, 5)
    assert rotation.for_date(date(2026, 10, 8)).slot.theme == "prawns"
    assert rotation.for_date(date(2026, 10, 8)).override is True
    assert rotation.for_date(date(2026, 10, 15)).slot.theme == "leftover rice"
    assert rotation.for_date(date(2026, 10, 12)).week == "A"


def test_missing_file_gives_defaults(tmp_path):
    rotation = Rotation.load(tmp_path / "nope.json", date(2026, 9, 28))
    assert rotation.weeks == DEFAULT_WEEKS


@pytest.mark.parametrize(
    "payload,message",
    [
        ({"weeks": [["breakfast"] * 6]}, "7 entries"),
        ({"weeks": [["pizza"] * 7]}, "unknown category"),
        ({"weeks": []}, "must not be empty"),
        ({"overrides": {"2026-10-01": 5}}, "entries must be"),
    ],
)
def test_bad_rotation_files(tmp_path, payload, message):
    path = tmp_path / "rotation.json"
    path.write_text(json.dumps(payload))
    with pytest.raises(RotationError, match=message):
        Rotation.load(path, date(2026, 9, 28))


def test_invalid_json(tmp_path):
    path = tmp_path / "rotation.json"
    path.write_text("{not json")
    with pytest.raises(RotationError, match="invalid JSON"):
        Rotation.load(path, date(2026, 9, 28))


def test_one_bake_a_day_alternating_western_and_eastern():
    from recipebot.rotation import bake_slots, daily_plan
    sides = []
    for i in range(6):
        day = date(2026, 10, 1) + timedelta(days=i)
        bakes = bake_slots(day)
        assert len(bakes) == 1 and bakes[0].category == "baking_cakes" and bake_slots(day) == bakes
        assert daily_plan(day)[-2] == (None, bakes[0])  # the bake comes after the meal
        sides.append(bakes[0].theme.split()[0])
    assert set(sides) == {"Western", "Eastern"}


def test_one_appliance_recipe_a_day_cycling_through_all_three():
    from recipebot.rotation import appliance_slots, daily_plan
    cats = []
    for i in range(3):
        day = date(2026, 10, 1) + timedelta(days=i)
        assert (None, appliance_slots(day)[0]) not in daily_plan(day)  # its own run, not in the meal and bake plan
        cats.append(appliance_slots(day)[0].category)
    assert set(cats) == {"ninja_multicooker", "vitamix_blender", "magimix_processor"}


def test_every_day_ends_with_a_different_chicken_breast_salad():
    from recipebot.rotation import CHICKEN_SALADS, daily_plan
    days = [date(2026, 10, 18) + timedelta(days=i) for i in range(len(CHICKEN_SALADS))]
    last = [daily_plan(d)[-1] for d in days]
    assert all(m == "breakfast" and s.category == "high_protein" and "chicken breast salad" in s.theme for m, s in last)
    assert len({s.theme for _, s in last}) == len(CHICKEN_SALADS)  # every style once before any repeats
    # 2027-01-01: 60 salads were out and the 15 styles kept coming round (9 of 29 salad slots failed in a month)
    assert len(CHICKEN_SALADS) >= 30 and len(set(CHICKEN_SALADS)) == len(CHICKEN_SALADS)
    assert all("rather than return an error" in s.theme for _, s in last)  # a way out when the style is used up


def test_meal_theme_gives_the_style_as_a_preference_not_a_rule():
    """39 of 48 high protein posts had been reworked by the model to fit a forced protein and cuisine pair."""
    from recipebot.rotation import PROTEINS, STYLES, daily_plan
    meal, slot = daily_plan(date(2026, 10, 1))[0]
    assert slot.theme.startswith(f"{meal} meal prep for workouts, built around ")
    assert any(p in slot.theme for p in PROTEINS) and any(f"{s} style is a preference" in slot.theme for s in STYLES)
    assert "pick another dish rather than change" in slot.theme


def test_appliance_theme_walks_through_an_idea_list():
    from recipebot.rotation import APPLIANCES, appliance_slots
    themes: dict[str, list[str]] = {}
    for i in range(3 * 4):  # four turns for each appliance
        slot = appliance_slots(date(2026, 10, 1) + timedelta(days=i))[0]
        themes.setdefault(slot.category, []).append(slot.theme)
    assert len(themes) == 3
    for category, seen in themes.items():
        assert len(set(seen)) == 4 and all(", for example " in t for t in seen), category  # a new idea every turn
    assert all(len(ideas) >= 8 and len(set(ideas)) == len(ideas) for _, _, ideas in APPLIANCES)
