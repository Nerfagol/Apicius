from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.models.foods import FoodAlias, FoodItem, FoodSource, FoodState
from app.models.users import User, UserRole
from app.services.external_foods import ExternalFoodCandidate
from app.services.food_catalog_import import (
    FoodCatalogImportConflictError,
    FoodCatalogImportError,
    FoodCatalogImportManifest,
    FoodCatalogImportService,
    StaleFoodCatalogPlanError,
    load_food_catalog_manifest,
)
from app.services.food_resolver import FoodCandidate, FoodResolutionStatus, FoodResolver


def _source_label(name: str, *, language: str = "en") -> dict:
    return {
        "name": name,
        "language": language,
        "evidence": [{"sheet": "Sheet1", "rows": [2]}],
    }


def _manifest(decisions: list[dict]) -> FoodCatalogImportManifest:
    label_count = sum(len(decision["source_labels"]) for decision in decisions)
    return FoodCatalogImportManifest.model_validate(
        {
            "schema_version": 1,
            "batch_id": "test-reviewed-batch",
            "expected_label_count": label_count,
            "provenance": {
                "workbook": "review.xlsx",
                "review_artifact": "review-output.xlsx",
                "notes": "Test-reviewed source inventory.",
            },
            "decisions": decisions,
        }
    )


def _packaged_create(
    canonical_name: str = "Brand Product",
    source_label: str = "brand product workbook",
) -> dict:
    return {
        "action": "create",
        "source_labels": [_source_label(source_label)],
        "reason": "Reviewed packaged product.",
        "create": {
            "canonical_name": canonical_name,
            "language": "en",
            "category": "Prepared Simple Foods",
            "emoji": "🍽️",
            "state": "packaged",
            "source": "manual",
            "source_reference": "workbook:review.xlsx:Sheet1!2",
            "confidence": "0.800",
            "nutrition": {
                "kcal_per_100g": "120",
                "protein_per_100g": "8",
                "fat_per_100g": "4",
                "carbs_per_100g": "12",
                "fiber_per_100g": None,
            },
            "validation": {"kind": "workbook_packaged"},
        },
    }


def _alias_decision(
    alias: str = "существующий продукт",
    target: str = "existing food",
) -> dict:
    return {
        "action": "add_alias",
        "source_labels": [_source_label(alias, language="ru")],
        "reason": "Reviewed translation.",
        "target": {"canonical_name": target},
    }


def _exclude_decision(label: str = "mixture") -> dict:
    return {
        "action": "exclude",
        "source_labels": [_source_label(label)],
        "reason": "Ambiguous recipe component.",
    }


async def _actor(
    session,
    *,
    telegram_id: int = 123,
    role: UserRole = UserRole.ADMIN,
    active: bool = True,
) -> User:
    user = User(
        telegram_user_id=telegram_id,
        display_name="Reviewer",
        role=role,
        is_active=active,
    )
    session.add(user)
    await session.flush()
    return user


async def _food(
    session,
    name: str = "existing food",
    *,
    archived: bool = False,
    kcal: str = "99",
) -> FoodItem:
    food = FoodItem(
        canonical_name=name,
        language="en",
        category="Prepared Simple Foods",
        emoji="🍽️",
        state=FoodState.GENERIC,
        kcal_per_100g=Decimal(kcal),
        protein_per_100g=Decimal("7"),
        fat_per_100g=Decimal("3"),
        carbs_per_100g=Decimal("10"),
        source=FoodSource.SEED,
        confidence=Decimal("0.900"),
        is_archived=archived,
    )
    session.add(food)
    await session.flush()
    return food


@pytest.mark.asyncio
async def test_reviewed_manifest_has_clean_preview_and_noop_second_apply(
    async_session, tmp_path,
) -> None:
    await _food(async_session)
    actor = await _actor(async_session)
    manifest_path = tmp_path / "review.json"
    manifest_path.write_text(
        _manifest([_packaged_create(), _alias_decision(), _exclude_decision()]).model_dump_json(),
        encoding="utf-8",
    )
    manifest = load_food_catalog_manifest(manifest_path)
    assert manifest.expected_label_count == 3
    service = FoodCatalogImportService()

    preview = await service.preview(async_session, manifest)
    assert preview["counts"]["conflicts"] == 0
    assert preview["counts"]["blocked"] == 0
    assert preview["counts"]["creates"] == 1

    await service.apply(
        async_session,
        manifest,
        expected_plan_hash=preview["plan_hash"],
        actor_telegram_id=actor.telegram_user_id,
    )
    second_preview = await service.preview(async_session, manifest)
    second_apply = await service.apply(
        async_session,
        manifest,
        expected_plan_hash=second_preview["plan_hash"],
        actor_telegram_id=actor.telegram_user_id,
    )

    assert second_preview["counts"]["conflicts"] == 0
    assert second_preview["counts"]["blocked"] == 0
    assert second_preview["counts"]["creates"] == 0
    assert second_preview["counts"]["aliases"] == 0
    assert second_apply["applied"] == {
        "created_food_ids": [],
        "added_alias_ids": [],
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("category", "Uncontrolled category"),
        ("state", "liquid"),
        ("emoji", "❓"),
    ],
)
def test_manifest_rejects_invalid_create_metadata(field: str, value: str) -> None:
    decision = _packaged_create()
    decision["create"][field] = value

    with pytest.raises(ValidationError):
        _manifest([decision])


def test_manifest_rejects_negative_nutrition_duplicate_labels_and_missing_evidence() -> None:
    negative = _packaged_create()
    negative["create"]["nutrition"]["kcal_per_100g"] = "-1"
    with pytest.raises(ValidationError):
        _manifest([negative])

    duplicate = [_exclude_decision("same label"), _exclude_decision(" SAME  LABEL ")]
    with pytest.raises(ValidationError):
        _manifest(duplicate)

    no_evidence = _exclude_decision()
    no_evidence["source_labels"][0]["evidence"] = []
    with pytest.raises(ValidationError):
        _manifest([no_evidence])


@pytest.mark.asyncio
async def test_preview_is_read_only_and_hash_is_stable(async_session) -> None:
    await _food(async_session)
    manifest = _manifest([_packaged_create(), _alias_decision(), _exclude_decision()])
    service = FoodCatalogImportService()
    before = await async_session.scalar(select(func.count()).select_from(FoodItem))

    first = await service.preview(async_session, manifest)
    second = await service.preview(async_session, manifest)
    after = await async_session.scalar(select(func.count()).select_from(FoodItem))

    assert before == after == 1
    assert first["plan_hash"] == second["plan_hash"]
    assert first["counts"] == {
        "creates": 1,
        "aliases": 1,
        "exclusions": 1,
        "noops": 0,
        "conflicts": 0,
        "blocked": 0,
    }


@pytest.mark.asyncio
async def test_generic_create_without_authoritative_source_is_blocked(async_session) -> None:
    decision = _packaged_create("Generic Ingredient", "generic ingredient")
    decision["create"].update(
        {
            "state": "generic",
            "source": None,
            "source_reference": None,
            "validation": {"kind": "pending_usda", "query": "generic ingredient"},
        }
    )
    report = await FoodCatalogImportService().preview(
        async_session, _manifest([decision])
    )

    assert report["counts"]["blocked"] == 1
    assert "USDA validation is still pending" in report["blocked"][0]["reasons"]


@pytest.mark.asyncio
async def test_preview_reports_archived_missing_ambiguous_and_cross_food_alias_conflicts(
    async_session,
) -> None:
    archived = await _food(async_session, "archived target", archived=True)
    existing = await _food(async_session, "existing food")
    other = await _food(async_session, "other food")
    async_session.add(
        FoodAlias(
            food_item_id=other.id,
            alias="занятый псевдоним",
            normalized_alias="занятый псевдоним",
            language="ru",
            is_default=False,
            is_ambiguous=False,
        )
    )
    await _food(async_session, "duplicate target")
    await _food(async_session, "duplicate target")
    await async_session.flush()

    decisions = [
        _alias_decision("архив", archived.canonical_name),
        _alias_decision("нет", "missing target"),
        _alias_decision("дубликат", "duplicate target"),
        _alias_decision("занятый псевдоним", existing.canonical_name),
    ]
    report = await FoodCatalogImportService().preview(
        async_session, _manifest(decisions)
    )

    assert report["counts"]["conflicts"] == 4
    reasons = {item["reason"] for item in report["conflicts"]}
    assert "alias target is archived" in reasons
    assert "alias target did not resolve to exactly one food" in reasons
    assert "alias is already owned by another food or planned action" in reasons


@pytest.mark.asyncio
async def test_preview_blocks_create_collision_with_archived_food(async_session) -> None:
    decision = _packaged_create()
    archived = await _food(
        async_session,
        decision["create"]["canonical_name"],
        archived=True,
    )
    archived.source = FoodSource.MANUAL
    archived.source_reference = decision["create"]["source_reference"]
    await async_session.flush()

    report = await FoodCatalogImportService().preview(
        async_session, _manifest([decision])
    )

    assert report["counts"]["conflicts"] == 1
    assert report["conflicts"][0]["reason"] == (
        "matching idempotent create is archived"
    )


@pytest.mark.asyncio
async def test_apply_creates_food_and_alias_without_overwriting_existing_nutrition(
    async_session,
) -> None:
    actor = await _actor(async_session)
    existing = await _food(async_session)
    manifest = _manifest([_packaged_create(), _alias_decision(), _exclude_decision()])
    service = FoodCatalogImportService()
    preview = await service.preview(async_session, manifest)

    result = await service.apply(
        async_session,
        manifest,
        expected_plan_hash=preview["plan_hash"],
        actor_telegram_id=actor.telegram_user_id,
    )
    await async_session.flush()

    foods = (
        await async_session.execute(
            select(FoodItem)
            .options(selectinload(FoodItem.aliases))
            .order_by(FoodItem.canonical_name)
        )
    ).scalars().unique().all()
    by_name = {food.canonical_name: food for food in foods}
    assert result["applied"]["created_food_ids"]
    assert by_name["Brand Product"].source == FoodSource.MANUAL
    assert by_name["Brand Product"].state == FoodState.PACKAGED
    assert by_name["Brand Product"].fiber_per_100g is None
    assert by_name["Brand Product"].confidence == Decimal("0.800")
    assert by_name["existing food"].kcal_per_100g == Decimal("99")
    assert [alias.alias for alias in by_name["existing food"].aliases] == [
        "существующий продукт"
    ]
    assert existing.id == by_name["existing food"].id


@pytest.mark.asyncio
async def test_apply_rejects_stale_hash_and_unauthorized_or_inactive_actor(
    async_session,
) -> None:
    admin = await _actor(async_session, telegram_id=1)
    readonly = await _actor(
        async_session, telegram_id=2, role=UserRole.READONLY
    )
    inactive = await _actor(async_session, telegram_id=3, active=False)
    manifest = _manifest([_packaged_create()])
    service = FoodCatalogImportService()

    with pytest.raises(StaleFoodCatalogPlanError):
        await service.apply(
            async_session,
            manifest,
            expected_plan_hash="0" * 64,
            actor_telegram_id=admin.telegram_user_id,
        )
    for actor in (readonly, inactive):
        with pytest.raises(FoodCatalogImportError):
            await service.apply(
                async_session,
                manifest,
                expected_plan_hash="0" * 64,
                actor_telegram_id=actor.telegram_user_id,
            )


@pytest.mark.asyncio
async def test_apply_is_idempotent_and_second_apply_is_a_clean_noop(
    async_session,
) -> None:
    actor = await _actor(async_session)
    await _food(async_session)
    manifest = _manifest([_packaged_create(), _alias_decision()])
    service = FoodCatalogImportService()
    first_preview = await service.preview(async_session, manifest)
    await service.apply(
        async_session,
        manifest,
        expected_plan_hash=first_preview["plan_hash"],
        actor_telegram_id=actor.telegram_user_id,
    )
    await async_session.flush()

    second_preview = await service.preview(async_session, manifest)
    second = await service.apply(
        async_session,
        manifest,
        expected_plan_hash=second_preview["plan_hash"],
        actor_telegram_id=actor.telegram_user_id,
    )
    food_count = await async_session.scalar(select(func.count()).select_from(FoodItem))
    alias_count = await async_session.scalar(select(func.count()).select_from(FoodAlias))

    assert second_preview["counts"]["creates"] == 0
    assert second_preview["counts"]["aliases"] == 0
    assert second_preview["counts"]["noops"] == 2
    assert second["applied"] == {
        "created_food_ids": [],
        "added_alias_ids": [],
    }
    assert food_count == 2
    assert alias_count == 2


@pytest.mark.asyncio
async def test_apply_does_not_write_any_part_of_a_conflicted_batch(
    async_session,
) -> None:
    actor = await _actor(async_session)
    await _food(async_session)
    conflict = _alias_decision("псевдоним", "missing target")
    manifest = _manifest([_packaged_create(), conflict])
    service = FoodCatalogImportService()
    preview = await service.preview(async_session, manifest)

    with pytest.raises(FoodCatalogImportConflictError):
        await service.apply(
            async_session,
            manifest,
            expected_plan_hash=preview["plan_hash"],
            actor_telegram_id=actor.telegram_user_id,
        )

    assert (
        await async_session.scalar(
            select(func.count())
            .select_from(FoodItem)
            .where(FoodItem.canonical_name == "Brand Product")
        )
        == 0
    )


class _FakeUsdaProvider:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def search(self, query: str) -> list[ExternalFoodCandidate]:
        self.queries.append(query)
        return [
            ExternalFoodCandidate(
                source=FoodSource.USDA,
                source_reference="usda:123",
                canonical_name="Generic Ingredient",
                brand_or_category="Foundation",
                state=FoodState.GENERIC,
                kcal_per_100g=Decimal("50"),
                protein_per_100g=Decimal("3"),
                fat_per_100g=Decimal("1"),
                carbs_per_100g=Decimal("8"),
                fiber_per_100g=Decimal("2"),
                sugar_per_100g=None,
                saturated_fat_per_100g=None,
                salt_per_100g=None,
                sodium_mg_per_100g=None,
                confidence=Decimal("0.800"),
            )
        ]


@pytest.mark.asyncio
async def test_validate_searches_usda_but_does_not_select_or_mutate_manifest() -> None:
    decision = _packaged_create("Generic Ingredient", "generic ingredient")
    decision["create"].update(
        {
            "state": "generic",
            "source": None,
            "source_reference": None,
            "nutrition": None,
            "validation": {
                "kind": "pending_usda",
                "query": "generic ingredient raw",
            },
        }
    )
    manifest = _manifest([decision])
    before = manifest.model_dump(mode="json")
    provider = _FakeUsdaProvider()

    report = await FoodCatalogImportService().validate_usda(manifest, provider)

    assert provider.queries == ["generic ingredient raw"]
    assert report["searches"][0]["candidates"][0]["source_reference"] == "usda:123"
    assert report["ready_for_preview"] is False
    assert report["issues"][0]["canonical_name"] == "Generic Ingredient"
    assert manifest.model_dump(mode="json") == before


@pytest.mark.asyncio
async def test_imported_english_and_russian_aliases_resolve_but_exclusion_does_not(
    async_session,
) -> None:
    actor = await _actor(async_session)
    target = await _food(async_session)
    manifest = _manifest(
        [
            _alias_decision("существующий продукт"),
            _exclude_decision("meat mixture"),
        ]
    )
    service = FoodCatalogImportService()
    preview = await service.preview(async_session, manifest)
    await service.apply(
        async_session,
        manifest,
        expected_plan_hash=preview["plan_hash"],
        actor_telegram_id=actor.telegram_user_id,
    )
    loaded = (
        await async_session.execute(
            select(FoodItem)
            .where(FoodItem.id == target.id)
            .options(selectinload(FoodItem.aliases))
        )
    ).scalar_one()
    resolver = FoodResolver(
        [
            FoodCandidate(
                food_item_id=str(loaded.id),
                canonical_name=loaded.canonical_name,
                aliases=[alias.alias for alias in loaded.aliases],
            )
        ]
    )

    assert resolver.resolve("existing food").status == FoodResolutionStatus.RESOLVED
    assert (
        resolver.resolve("существующий продукт").food_item_id == str(target.id)
    )
    assert resolver.resolve("meat mixture").status == FoodResolutionStatus.UNRESOLVED
