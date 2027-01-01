"""Section 3 of the prompt pack: what the app checks before posting.

Anything that fails a check is dropped, not patched. Checks that are not in section 3 but
follow from the field rules only produce warnings, which the pipeline logs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from recipebot.categories import Category, get_category, is_known
from recipebot.history import History
from recipebot.models import ModelReply, Recipe
from recipebot.textutil import main_ingredient_name, normalise_title, normalise_url
from recipebot.web import Fetcher, is_bot_wall, is_homepage, page_looks_like_recipe, page_rating

MAX_INGREDIENTS = 10
MAX_STEPS = 8
MAX_STEP_CHARS = 220

ALLOWED_UNITS = {"g", "ml", "tsp", "tbsp", "piece", "clove", "head", "stalk", "can", "slice", "pinch"}
ALLOWED_TAGS = {
    "one pan", "one pot", "weeknight", "weekend", "meal prep", "rice cooker", "no oven", "tray bake",
    "stir fry", "steamed", "braised", "soup", "noodles", "rice", "salad", "hawker style", "freezer friendly",
    "lunchbox", "kid friendly", "vegetarian", "spicy", "sweet", "budget", "leftovers", "no cook",
    "under 20 minutes",
}

# Salt, pepper, sugar, cooking oil and water do not count towards the ingredient cap.
# The patterns run on a cleaned name (lowercase, parentheses and the part after a comma removed,
# leading "a pinch of" and trailing "to taste" style qualifiers stripped).
_SALT = (
    r"(?:(?:sea|table|kosher|fine|flaky|flaked|coarse|rock|himalayan|pink|iodised|iodized|cooking|plain|regular|"
    r"garlic|celery|onion|seasoned|seasoning|smoked|black|maldon|natural|salt|or)\s+){0,3}salt(?:\s+flakes)?"
)
_PEPPER = (
    r"(?:(?:ground|white|black|freshly|cracked|crushed|coarse|coarsely|fine|finely|mixed|whole|or)\s+){0,3}"
    r"(?:pepper|peppercorns?)(?:\s+powder)?"
)
_FREE_PATTERNS = [
    re.compile(rf"^{_SALT}$"),
    re.compile(rf"^{_PEPPER}$"),
    re.compile(
        r"^(?:(?:white|brown|caster|castor|granulated|raw|icing|powdered|light|dark|soft|palm|rock|coconut|fine|"
        r"demerara|golden|plain|regular|superfine|confectioners'?|cane|muscovado|or)\s+){0,3}sugar$"
    ),
    re.compile(r"^gula\s+melaka$"),
    re.compile(
        r"^(?:(?:cooking|vegetable|neutral|flavourless|flavorless|canola|rapeseed|sunflower|peanut|groundnut|corn|rice|bran|"
        r"soybean|soya|soy|olive|extra|virgin|extra-virgin|light|frying|plain|regular|any|or|blended|grapeseed|avocado|coconut)\s+){0,4}oil$"
    ),
    re.compile(
        r"^(?:(?:hot|warm|lukewarm|cold|boiling|boiled|ice|iced|tap|filtered|room|temperature|drinking|plain|cool|tepid|"
        r"just|freshly|recently|or)\s+){0,3}water$"
    ),
    re.compile(r"^(?:crushed\s+|shaved\s+)?ice(?:\s+cubes?)?$"),
    re.compile(r"^(?:(?:non-stick|nonstick|cooking|olive|canola|vegetable|avocado|coconut|oil)\s+){0,3}spray$"),
]
_JOINERS = re.compile(r"\s*(?:\bor\b|\band\b|&|/|\+)\s*")
_LEADING_QUALIFIERS = re.compile(r"^(?:a\s+)?(?:pinch|dash|splash|drizzle|little|bit|few\s+drops|generous\s+pinch|big\s+pinch)\s+of\s+")
_TRAILING_QUALIFIERS = re.compile(
    r"\s*(?:,|\bor\b)?\s*(?:to taste|as needed|as required|optional|if needed|to season|for seasoning|for frying|for cooking|"
    r"for greasing|for greasing the (?:pan|tin)|for the pan|for the wok|for the tin|to cover|for boiling|for blanching|to serve|"
    r"for serving|for dusting|for drizzling|for brushing|for rolling|for shallow frying|for deep frying|for the dough|for the batter|"
    r"to thin|for sprinkling|plus extra.*|plus more.*|or more.*|such as .*|like .*|or other .*|or similar.*)\s*$"
)


@dataclass
class Rejection:
    index: int
    title: str | None
    reason: str

    def __str__(self) -> str:
        label = self.title or f"recipe {self.index + 1}"
        return f"{label}: {self.reason}"


@dataclass
class ValidationResult:
    accepted: list[Recipe] = field(default_factory=list)
    rejected: list[Rejection] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def clean_ingredient_name(item: str) -> str:
    name = main_ingredient_name(item).strip("'\" ")
    name = _LEADING_QUALIFIERS.sub("", name)
    for _ in range(2):
        name = _TRAILING_QUALIFIERS.sub("", name).strip(" ,'\"")
    return name


def _matches_free(name: str) -> bool:
    return any(p.match(name) for p in _FREE_PATTERNS)


def is_free_ingredient(item: str) -> bool:
    name = clean_ingredient_name(item)
    if _matches_free(name):
        return True
    # "salt and pepper", "sea salt or kosher salt" are free; "salt or soy sauce" counts, because one
    # of the alternatives is a real ingredient.
    parts = [part.strip() for part in _JOINERS.split(name) if part.strip()]
    if len(parts) > 1:
        return all(_matches_free(part) for part in parts)
    return False


def counted_ingredients(recipe: Recipe) -> list[str]:
    return [i.item for i in recipe.ingredients if not is_free_ingredient(i.item)]


def check_time_caps(recipe: Recipe, category: Category) -> str | None:
    if category.hands_on_cap is not None and recipe.prep_minutes > category.hands_on_cap:
        return f"prep_minutes {recipe.prep_minutes} exceeds the {category.hands_on_cap} minute hands on cap for {category.key}"
    if category.total_cap is not None and recipe.total_minutes > category.total_cap:
        return f"total_minutes {recipe.total_minutes} exceeds the {category.total_cap} minute cap for {category.key}"
    return None


def check_static(recipe: Recipe, brief_category: str) -> str | None:
    """The section 3 checks that need no network or history. Returns a reason or None."""
    if recipe.category != brief_category:
        return f"category '{recipe.category}' does not match the brief's '{brief_category}'"
    if recipe.difficulty not in {"easy", "medium"}:
        return f"difficulty '{recipe.difficulty}' is not easy or medium"
    if recipe.prep_minutes < 0 or recipe.cook_minutes < 0 or recipe.total_minutes <= 0:
        return "minutes must be positive"
    cap_problem = check_time_caps(recipe, get_category(brief_category))
    if cap_problem:
        return cap_problem
    counted = counted_ingredients(recipe)
    if len(counted) > MAX_INGREDIENTS:
        return f"{len(counted)} ingredients after removing salt, pepper, sugar, oil and water (cap is {MAX_INGREDIENTS})"
    if not recipe.ingredients:
        return "no ingredients"
    if not 1 <= len(recipe.steps) <= MAX_STEPS:
        return f"{len(recipe.steps)} steps (must be 1 to {MAX_STEPS})"
    for i, step in enumerate(recipe.steps, start=1):
        if not step or not step.strip():
            return f"step {i} is empty"
        if len(step) > MAX_STEP_CHARS:
            return f"step {i} is {len(step)} characters (cap is {MAX_STEP_CHARS})"
    if not recipe.source.url.startswith("https://"):
        return f"source.url does not start with https:// ({recipe.source.url!r})"
    if is_homepage(recipe.source.url):
        return f"source.url is a homepage, not a recipe page ({recipe.source.url})"
    if not recipe.title.strip():
        return "title is empty"
    return None


BOT_WALLED = "bot walled"


MIN_BAKE_RATING = 4.3


def check_source_page(recipe: Recipe, fetcher: Fetcher) -> str | None:
    """None when the page checks out, BOT_WALLED when a bot check hides it, else the reason to drop."""
    result = fetcher.fetch(recipe.source.url)
    if result.error:
        return f"source page could not be fetched ({result.error})"
    if is_bot_wall(result):
        return BOT_WALLED
    if result.status != 200:
        return f"source page returned HTTP {result.status}"
    if is_homepage(result.final_url):
        return f"source page redirected to the homepage ({result.final_url})"
    if not page_looks_like_recipe(result.text):
        return "source page does not mention ingredients and has no schema.org Recipe data"
    if recipe.category == "baking_cakes":  # the owner: bakes must be ones with a high success rate
        rating = page_rating(result.text)
        if rating and rating[0] < MIN_BAKE_RATING:
            return f"bake rated {rating[0]} stars from {rating[1]} ratings (needs {MIN_BAKE_RATING}+)"
    return None


def soft_warnings(recipe: Recipe, brief_category: str) -> list[str]:
    """Field rule drift worth logging but not worth dropping a good recipe over."""
    warnings: list[str] = []
    label = recipe.title
    bad_units = sorted({i.unit for i in recipe.ingredients if i.unit not in ALLOWED_UNITS})
    if bad_units:
        warnings.append(f"{label}: units outside the allowed list: {', '.join(bad_units)}")
    bad_tags = [t for t in recipe.tags if t not in ALLOWED_TAGS]
    if bad_tags:
        warnings.append(f"{label}: tags outside the allowed list: {', '.join(bad_tags)}")
    if len(recipe.tips) > 2:
        warnings.append(f"{label}: {len(recipe.tips)} tips (prompt allows at most 2)")
    if len(recipe.title) >= 60:
        warnings.append(f"{label}: title is {len(recipe.title)} characters (prompt asks for under 60)")
    if brief_category == "high_protein" and recipe.protein_per_serving_g is None:
        warnings.append(f"{label}: high_protein recipe without protein_per_serving_g")
    if not recipe.storage:  # every post is meal prep, so say how long it keeps
        warnings.append(f"{label}: {brief_category} recipe without storage")
    if recipe.total_minutes < recipe.prep_minutes or recipe.total_minutes < recipe.cook_minutes:
        warnings.append(f"{label}: total_minutes is smaller than prep or cook minutes")
    if recipe.nutrition_per_serving is None:
        warnings.append(f"{label}: no nutrition_per_serving estimate (line dropped)")
    elif recipe.nutrition is None:
        warnings.append(f"{label}: implausible nutrition_per_serving {recipe.nutrition_per_serving.model_dump()} (line dropped)")
    if recipe.cost_estimate is None:
        warnings.append(f"{label}: no cost_estimate (line dropped)")
    elif recipe.cost is None:
        warnings.append(f"{label}: implausible cost_estimate {recipe.cost_estimate.model_dump()} (line dropped)")
    return warnings


def parse_recipe(raw: Any) -> tuple[Recipe | None, str | None]:
    try:
        return Recipe.model_validate(raw), None
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:4])
        return None, f"does not match the recipe schema ({problems})"


def main_ingredient(recipe: Recipe) -> str | None:
    staples = {s.lower().strip() for s in recipe.pantry_staples}
    for ingredient in recipe.ingredients:
        if is_free_ingredient(ingredient.item):
            continue
        if ingredient.item.lower().strip() in staples:
            continue
        return main_ingredient_name(ingredient.item)
    for ingredient in recipe.ingredients:
        if not is_free_ingredient(ingredient.item):
            return main_ingredient_name(ingredient.item)
    return None


def validate_reply(
    reply: ModelReply,
    brief_category: str,
    *,
    history: History | None,
    fetcher: Fetcher | None,
    check_pages: bool = True,
) -> ValidationResult:
    """Runs every section 3 check on every recipe. Recipes are validated one by one so a bad
    one never takes a good one down with it."""
    result = ValidationResult()
    if not is_known(brief_category):
        result.rejected.append(Rejection(-1, None, f"unknown brief category {brief_category!r}"))
        return result
    if reply.is_error:
        return result

    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    for index, raw in enumerate(reply.recipes):
        title = raw.get("title") if isinstance(raw, dict) else None
        recipe, problem = parse_recipe(raw)
        if recipe is None:
            result.rejected.append(Rejection(index, title, problem or "unparseable"))
            continue
        problem = check_static(recipe, brief_category)
        if problem:
            result.rejected.append(Rejection(index, recipe.title, problem))
            continue
        url_key = normalise_url(recipe.source.url)
        title_key = normalise_title(recipe.title)
        if history is not None:
            if history.has_url(recipe.source.url):
                result.rejected.append(Rejection(index, recipe.title, f"source.url was already sent ({recipe.source.url})"))
                continue
            if history.has_title(recipe.title):
                result.rejected.append(Rejection(index, recipe.title, "a recipe with the same title was already sent"))
                continue
        if url_key in seen_urls:
            result.rejected.append(Rejection(index, recipe.title, "duplicates the url of another recipe in this run"))
            continue
        if title_key in seen_titles:
            result.rejected.append(Rejection(index, recipe.title, "duplicates the title of another recipe in this run"))
            continue
        if check_pages:
            if fetcher is None:
                raise ValueError("check_pages requires a fetcher")
            problem = check_source_page(recipe, fetcher)
            if problem == BOT_WALLED and brief_category == "baking_cakes":
                # A bake is only as good as its quantities. Behind a bot check the page can be neither
                # rated nor rewritten from (Pipeline._from_page), so the model picks another page.
                problem = f"source page is behind a bot check and cannot be read, choose a bake from another site ({recipe.source.url})"
            if problem == BOT_WALLED:
                # ponytail: a walled page is kept unverified; a made up URL on such a site would slip through.
                result.warnings.append(f"{recipe.title}: source page is behind a bot check, link not verified ({recipe.source.url})")
            elif problem:
                result.rejected.append(Rejection(index, recipe.title, problem))
                continue
        seen_urls.add(url_key)
        seen_titles.add(title_key)
        result.warnings.extend(soft_warnings(recipe, brief_category))
        result.accepted.append(recipe)
    return result
