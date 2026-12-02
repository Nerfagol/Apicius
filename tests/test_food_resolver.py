from app.services.food_resolver import FoodCandidate, FoodResolutionStatus, FoodResolver


def test_resolves_exact_alias_match():
    resolver = FoodResolver(
        [
            FoodCandidate(
                food_item_id="oil-1",
                canonical_name="olive oil",
                aliases=["olive oil", "оливковое масло"],
            )
        ]
    )

    result = resolver.resolve("оливковое масло")

    assert result.status == FoodResolutionStatus.RESOLVED
    assert result.food_item_id == "oil-1"


def test_requires_clarification_for_ambiguous_alias():
    resolver = FoodResolver(
        [
            FoodCandidate(
                food_item_id="oil-1",
                canonical_name="olive oil",
                aliases=["масло"],
                is_ambiguous=True,
            ),
            FoodCandidate(
                food_item_id="butter-1",
                canonical_name="butter 82%",
                aliases=["масло"],
                is_ambiguous=True,
            ),
        ]
    )

    result = resolver.resolve("масло")

    assert result.status == FoodResolutionStatus.NEEDS_CLARIFICATION
    assert {candidate.food_item_id for candidate in result.candidates} == {"oil-1", "butter-1"}


def test_user_default_wins_for_alias():
    resolver = FoodResolver(
        [
            FoodCandidate(
                food_item_id="oil-1",
                canonical_name="olive oil",
                aliases=["масло"],
                is_ambiguous=True,
                is_default_for_alias=True,
            ),
            FoodCandidate(
                food_item_id="butter-1",
                canonical_name="butter 82%",
                aliases=["масло"],
                is_ambiguous=True,
            ),
        ]
    )

    result = resolver.resolve("масло")

    assert result.status == FoodResolutionStatus.RESOLVED
    assert result.food_item_id == "oil-1"


def test_unresolved_food_is_not_auto_accepted():
    resolver = FoodResolver([])

    result = resolver.resolve("rare supermarket sauce")

    assert result.status == FoodResolutionStatus.UNRESOLVED
    assert result.food_item_id is None
