from app.services.food_matcher import FoodMatcher, FoodMatchStatus
from app.services.food_resolver import FoodCandidate


def test_exact_match_resolves_without_suggestions():
    matcher = FoodMatcher(
        [
            FoodCandidate(
                food_item_id="oil-1",
                canonical_name="olive oil",
                aliases=["оливковое масло"],
            ),
            FoodCandidate(food_item_id="butter-1", canonical_name="butter 82%"),
        ]
    )

    result = matcher.match("оливковое масло")

    assert result.status == FoodMatchStatus.RESOLVED
    assert result.food_item_id == "oil-1"
    assert result.suggestions == []


def test_fuzzy_match_suggests_candidates_without_auto_accepting():
    matcher = FoodMatcher(
        [
            FoodCandidate(food_item_id="chicken-1", canonical_name="chicken breast raw"),
            FoodCandidate(food_item_id="thigh-1", canonical_name="chicken thigh skinless"),
            FoodCandidate(food_item_id="oil-1", canonical_name="olive oil"),
        ]
    )

    result = matcher.match("chiken brest")

    assert result.status == FoodMatchStatus.SUGGESTED
    assert result.food_item_id is None
    assert [candidate.food_item_id for candidate in result.suggestions][:1] == ["chicken-1"]


def test_no_fuzzy_match_remains_unresolved():
    matcher = FoodMatcher([FoodCandidate(food_item_id="oil-1", canonical_name="olive oil")])

    result = matcher.match("rare supermarket sauce")

    assert result.status == FoodMatchStatus.UNRESOLVED
    assert result.suggestions == []
