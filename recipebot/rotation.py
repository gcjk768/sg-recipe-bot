"""The posting rotation: which category and theme a given date gets.

Week A and Week B come from the prompt pack. data/rotation.json can replace the weeks and add
single day overrides, so occasional categories (breakfast, sides, sauces_basics, use_it_up,
custom) can be slotted in without touching code:

{
  "weeks": [
    [{"category": "high_protein"}, {"category": "chinese_daily"}, ...7 entries, Monday first...],
    [{"category": "quick_20"}, ...]
  ],
  "overrides": {
    "2026-10-03": {"category": "use_it_up", "theme": "half a cabbage"}
  }
}
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from recipebot.categories import is_known

WEEK_LABELS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


@dataclass(frozen=True)
class Slot:
    category: str
    theme: str | None = None

    @property
    def theme_text(self) -> str:
        return self.theme if self.theme else "none"


@dataclass(frozen=True)
class ScheduledSlot:
    day: date
    week: str
    slot: Slot
    override: bool = False


DEFAULT_WEEKS: list[list[Slot]] = [[Slot("high_protein")] * 7]  # one week, Monday to Sunday


PER_MEAL = 1  # recipes per meal slot
MEALS_PER_DAY = 1  # the owner, 2026-10-09: one high protein meal a day (rotating breakfast, lunch, dinner) is enough
MAIN_CATEGORIES = ("high_protein",)  # the owner, 2026-10-04: the bot only posts high protein meal prep
PROTEINS = (
    "chicken breast", "eggs", "firm tofu", "lean beef mince", "canned tuna", "prawns", "lentils",
    "Greek yogurt", "chickpeas", "fish fillet", "minced pork", "edamame", "cottage cheese", "tau kwa",
    "sardines", "chicken thigh", "salmon",
)  # PER_MEAL of them, so no two posts of a meal share a main protein


STYLES = (
    "Cantonese", "Hokkien", "Teochew", "Hakka", "Hainanese", "Sichuan", "Shanghainese", "Taiwanese",
    "Hong Kong", "Peranakan", "Malay", "Japanese", "Korean", "Thai", "Vietnamese", "Western",
    "Italian", "French", "Mexican", "Middle Eastern", "Mediterranean",
)  # the owner, 2026-10-08: more cuisines, Chinese broken down by dialect


BAKES_PER_DAY = (1, 1)  # the owner, 2026-10-09: one bake a day (was 1 to 5); themes alternate Western and Eastern
BAKES = (
    ("Western", "banana bread"), ("Eastern", "pandan chiffon cake"), ("Western", "brownies"),
    ("Eastern", "kuih bahulu"), ("Western", "butter cake"), ("Eastern", "huat kueh or ma lai gao (steamed cake)"),
    ("Western", "muffins"), ("Eastern", "castella"), ("Western", "scones"), ("Eastern", "egg tarts"),
    ("Western", "cookies"), ("Eastern", "Japanese cotton cheesecake"), ("Western", "carrot cake"),
    ("Eastern", "dorayaki"), ("Western", "pound cake"), ("Eastern", "kaya or coconut bake"),
    ("Western", "apple crumble"), ("Eastern", "Hokkaido chiffon cupcakes"),
)


def bake_slots(day: date) -> list[Slot]:
    """1 to 5 cakes and bakes, how many seeded by the date so a restart plans the same day the
    same way; themes walk through BAKES, alternating Western and Eastern."""
    n = random.Random(day.toordinal()).randint(*BAKES_PER_DAY)
    start = day.toordinal() * BAKES_PER_DAY[1]
    return [
        Slot("baking_cakes", f"{side} bake, for example {example}")
        for side, example in (BAKES[(start + i) % len(BAKES)] for i in range(n))
    ]


# the owner, 2026-10-18: one chicken breast salad a day that he can take away for breakfast, a different style each day.
# 2027-01-01: 15 more styles, old and new taking turns. After 60 salads the first 15 kept coming round
# and the slot failed 9 times in a month (every salad the model found was already sent).
CHICKEN_SALADS = (
    "Caesar with a light yogurt dressing", "Sichuan bang bang chicken",
    "Greek", "Thai larb with herbs and lime",
    "Japanese sesame (goma)", "Indonesian gado gado with peanut sauce",
    "Thai", "Japanese soba noodle",
    "Vietnamese", "chicken shawarma with garlic yogurt sauce",
    "Chinese shredded chicken (liang ban ji si)", "Moroccan couscous and chickpea",
    "Korean", "Indian tandoori chicken with cucumber raita",
    "Mexican", "Chinese glass noodle (liang ban fen si)",
    "Cobb", "Vietnamese rice noodle (bun ga)",
    "curry chicken salad", "Nicoise style with green beans, egg and potato",
    "Italian pesto", "buffalo chicken with a yogurt ranch dressing",
    "Waldorf", "teriyaki chicken and edamame",
    "Malay kerabu", "honey mustard with apple and cabbage slaw",
    "Middle Eastern fattoush", "quinoa, lemon and herb",
    "Cantonese ginger scallion", "roasted sweet potato and spinach",
)


def chicken_salad_slot(day: date) -> Slot:
    """The day's chicken breast salad, walking through CHICKEN_SALADS by date."""
    style = CHICKEN_SALADS[day.toordinal() % len(CHICKEN_SALADS)]
    return Slot(
        "high_protein",
        f"takeaway breakfast: a chicken breast salad ({style}), made the night before, "
        "that travels in a lunchbox and is eaten cold. If every such salad you find is in already_sent, "
        "pick a different cold chicken breast lunchbox dish in that style (a grain bowl, cold noodles or a wrap) "
        "rather than return an error",
    )


# the owner, 2026-10-17: one recipe a day for his appliances, one after another.
# 2027-01-01: each turn names one idea from the list (like BAKES), so the search starts somewhere new
# instead of at the same "soup or dip" every third day. Every idea fits its category's time cap.
APPLIANCES = (
    ("ninja_multicooker", "one pot dinner or soup in the Ninja multi cooker", (
        "pressure cooked chicken curry", "pork rib and lotus root soup", "one pot chicken rice", "beef stew",
        "lentil dal", "chicken and mushroom congee", "chilli con carne", "braised soy sauce chicken",
        "pumpkin soup", "steamed fish with ginger", "pulled chicken for wraps", "tomato and egg drop soup",
    )),
    ("vitamix_blender", "smoothie, soup, sauce or dip in the Vitamix", (
        "green smoothie", "oat milk", "tomato soup blended hot", "hummus", "satay peanut sauce",
        "banana oat pancake batter", "frozen fruit sorbet", "mushroom soup", "sesame salad dressing",
        "smoothie bowl", "chilli sauce for chicken rice", "black sesame paste",
    )),
    ("magimix_processor", "dough, dip, slaw or paste in the Magimix", (
        "coleslaw", "basil pesto", "fish paste for fishballs or otah", "cauliflower fried rice", "falafel mix",
        "curry paste (rempah)", "scone dough", "chicken patties", "carrot and cabbage slaw with sesame dressing",
        "energy balls", "potato rosti", "yogurt flatbread dough",
    )),
)


def appliance_slots(day: date) -> list[Slot]:
    """One recipe for the day's appliance, walking through APPLIANCES by date; each appliance's own
    turns walk through its idea list."""
    category, theme, ideas = APPLIANCES[day.toordinal() % len(APPLIANCES)]
    idea = ideas[(day.toordinal() // len(APPLIANCES)) % len(ideas)]
    return [Slot(category, f"{theme}, for example {idea}")]


def daily_plan(day: date) -> list[tuple[str | None, Slot]]:
    """The scheduled day's posts as (meal, slot): MEALS_PER_DAY meals (rotating breakfast, lunch, dinner), PER_MEAL each, all
    high protein meal prep, each built around a different main protein (shifted by one each day),
    then the day's bakes, which carry no forced meal tag, then the chicken breast salad."""
    shift = day.toordinal() % len(PROTEINS)
    plan: list[tuple[str | None, Slot]] = []
    meals = ("breakfast", "lunch", "dinner")
    start = day.toordinal() % len(meals)
    for meal in (meals[(start + m) % len(meals)] for m in range(MEALS_PER_DAY)):
        for i in range(PER_MEAL):
            protein = PROTEINS[(shift + i) % len(PROTEINS)]
            style = STYLES[(day.toordinal() * 3 + len(plan)) % len(STYLES)]
            # 2027-01-01: the cuisine was forced ("Teochew style canned tuna") and the model rebuilt recipes to fit.
            plan.append((meal, Slot("high_protein", (
                f"{meal} meal prep for workouts, built around {protein}. {style} style is a preference, not a rule: "
                f"if no real {style} recipe fits, use any cuisine, and pick another dish rather than change "
                "a recipe's ingredients or quantities to fit"))))
    plan += [(None, slot) for slot in bake_slots(day)]
    plan.append(("breakfast", chicken_salad_slot(day)))
    return plan  # the appliance recipes are a separate run, see appliance_slots


class RotationError(ValueError):
    pass


@dataclass
class Rotation:
    weeks: list[list[Slot]]
    overrides: dict[date, Slot]
    epoch: date

    @classmethod
    def default(cls, epoch: date) -> "Rotation":
        return cls(weeks=[list(w) for w in DEFAULT_WEEKS], overrides={}, epoch=epoch)

    @classmethod
    def load(cls, path: Path | None, epoch: date) -> "Rotation":
        rotation = cls.default(epoch)
        if path is None or not Path(path).is_file():
            return rotation
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise RotationError(f"{path}: invalid JSON: {exc}") from exc
        if "weeks" in data:
            weeks = []
            for i, week in enumerate(data["weeks"]):
                if len(week) != 7:
                    raise RotationError(f"{path}: week {i + 1} must have 7 entries (Monday first), got {len(week)}")
                weeks.append([_slot_from(entry, f"{path}: week {i + 1}") for entry in week])
            if not weeks:
                raise RotationError(f"{path}: weeks must not be empty")
            rotation.weeks = weeks
        if "epoch" in data:
            rotation.epoch = date.fromisoformat(data["epoch"])
        for key, entry in (data.get("overrides") or {}).items():
            rotation.overrides[date.fromisoformat(key)] = _slot_from(entry, f"{path}: override {key}")
        return rotation

    def for_date(self, day: date) -> ScheduledSlot:
        if day in self.overrides:
            return ScheduledSlot(day=day, week="override", slot=self.overrides[day], override=True)
        # Align the epoch to the Monday of its week so any date works as an epoch.
        epoch_monday = self.epoch - timedelta(days=self.epoch.weekday())
        delta_days = (day - epoch_monday).days
        week_index = (delta_days // 7) % len(self.weeks)
        weekday = day.weekday()
        return ScheduledSlot(day=day, week=WEEK_LABELS[week_index % len(WEEK_LABELS)], slot=self.weeks[week_index][weekday])

    def upcoming(self, start: date, days: int = 14) -> list[ScheduledSlot]:
        return [self.for_date(start + timedelta(days=i)) for i in range(days)]


def _slot_from(entry: object, where: str) -> Slot:
    if isinstance(entry, str):
        category, theme = entry, None
    elif isinstance(entry, dict):
        category = entry.get("category")
        theme = entry.get("theme") or None
    else:
        raise RotationError(f"{where}: entries must be strings or objects with a category")
    if not isinstance(category, str) or not is_known(category):
        raise RotationError(f"{where}: unknown category {category!r}")
    return Slot(category, theme)
