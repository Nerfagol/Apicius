from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.foods import (
    FOOD_CATEGORY_OPTIONS,
    FoodAlias,
    FoodItem,
    FoodSource,
    FoodState,
)
from app.models.users import User, UserRole
from app.services.external_foods import UsdaFoodDataProvider
from app.services.food_resolver import normalize_food_name

MANIFEST_SCHEMA_VERSION = 1
IMPORT_CATEGORY_EMOJIS = {
    "Meat & Poultry": "🥩",
    "Fish & Seafood": "🐟",
    "Vegetables": "🥦",
    "Fruit": "🍎",
    "Grains & Starches": "🍚",
    "Dairy & Eggs": "🥚",
    "Fats & Oils": "🫒",
    "Nuts & Seeds": "🥜",
    "Snacks & Sweets": "🍫",
    "Prepared Simple Foods": "🍽️",
    "Seasonings & Condiments": "🧂",
}

ImportAction = Literal["create", "add_alias", "exclude"]
ValidationKind = Literal[
    "pending_usda",
    "usda",
    "documented_authoritative",
    "workbook_packaged",
]


class FoodCatalogImportError(ValueError):
    pass


class StaleFoodCatalogPlanError(FoodCatalogImportError):
    pass


class FoodCatalogImportConflictError(FoodCatalogImportError):
    pass


class SourceEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sheet: str
    rows: list[int]

    @field_validator("sheet")
    @classmethod
    def validate_sheet(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("source sheet cannot be empty")
        return value

    @field_validator("rows")
    @classmethod
    def validate_rows(cls, value: list[int]) -> list[int]:
        rows = sorted(set(value))
        if not rows or rows[0] < 1:
            raise ValueError("source evidence must include positive row numbers")
        return rows


class SourceLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    language: Literal["en", "ru"]
    evidence: list[SourceEvidence]

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        value = value.strip()
        if not normalize_food_name(value):
            raise ValueError("source label cannot be empty")
        return value

    @field_validator("evidence")
    @classmethod
    def validate_evidence(cls, value: list[SourceEvidence]) -> list[SourceEvidence]:
        if not value:
            raise ValueError("source label must include sheet and row evidence")
        return value


class AliasSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alias: str
    language: Literal["en", "ru"]

    @field_validator("alias")
    @classmethod
    def validate_alias(cls, value: str) -> str:
        value = value.strip()
        if not normalize_food_name(value):
            raise ValueError("alias cannot be empty")
        return value


class NutritionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kcal_per_100g: Decimal = Field(ge=0)
    protein_per_100g: Decimal = Field(ge=0)
    fat_per_100g: Decimal = Field(ge=0)
    carbs_per_100g: Decimal = Field(ge=0)
    fiber_per_100g: Decimal | None = Field(default=None, ge=0)
    sugar_per_100g: Decimal | None = Field(default=None, ge=0)
    saturated_fat_per_100g: Decimal | None = Field(default=None, ge=0)
    salt_per_100g: Decimal | None = Field(default=None, ge=0)
    sodium_mg_per_100g: Decimal | None = Field(default=None, ge=0)


class ValidationEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ValidationKind
    query: str | None = None
    source_reference: str | None = None
    reviewer_note: str | None = None

    @field_validator("query", "source_reference", "reviewer_note")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class CreateFoodSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    canonical_name: str
    language: Literal["en", "ru"] | None = "en"
    category: str
    emoji: str
    state: FoodState
    source: FoodSource | None = None
    source_reference: str | None = None
    confidence: Decimal = Field(default=Decimal("0.800"), ge=0, le=1)
    nutrition: NutritionSpec | None = None
    validation: ValidationEvidence
    extra_aliases: list[AliasSpec] = Field(default_factory=list)
    reviewer_note: str | None = None

    @field_validator("canonical_name", "emoji")
    @classmethod
    def validate_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("value cannot be empty")
        return value

    @field_validator("category")
    @classmethod
    def validate_category(cls, value: str) -> str:
        if value not in FOOD_CATEGORY_OPTIONS:
            raise ValueError(f"unsupported food category: {value}")
        return value

    @field_validator("source_reference", "reviewer_note")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @model_validator(mode="after")
    def validate_import_category_icon(self) -> CreateFoodSpec:
        expected_emoji = IMPORT_CATEGORY_EMOJIS.get(self.category)
        if expected_emoji is None:
            raise ValueError(
                f"category {self.category!r} is not available for reviewed imports"
            )
        if self.emoji != expected_emoji:
            raise ValueError(
                f"category {self.category!r} requires emoji {expected_emoji!r}"
            )
        return self


class TargetSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    canonical_name: str
    source_reference: str | None = None

    @field_validator("canonical_name")
    @classmethod
    def validate_canonical_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("target canonical name cannot be empty")
        return value

    @field_validator("source_reference")
    @classmethod
    def strip_source_reference(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class ImportDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: ImportAction
    source_labels: list[SourceLabel]
    reason: str
    create: CreateFoodSpec | None = None
    target: TargetSpec | None = None

    @field_validator("source_labels")
    @classmethod
    def validate_source_labels(cls, value: list[SourceLabel]) -> list[SourceLabel]:
        if not value:
            raise ValueError("decision must include at least one source label")
        return value

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("decision reason cannot be empty")
        return value

    @model_validator(mode="after")
    def validate_action_payload(self) -> ImportDecision:
        if self.action == "create" and (self.create is None or self.target is not None):
            raise ValueError("create decisions require create data and no target")
        if self.action == "add_alias" and (self.target is None or self.create is not None):
            raise ValueError("add_alias decisions require a target and no create data")
        if self.action == "exclude" and (self.create is not None or self.target is not None):
            raise ValueError("exclude decisions cannot include create or target data")
        return self


class ManifestProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workbook: str
    review_artifact: str
    notes: str

    @field_validator("workbook", "review_artifact", "notes")
    @classmethod
    def validate_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("provenance fields cannot be empty")
        return value


class FoodCatalogImportManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int
    batch_id: str
    expected_label_count: int = Field(gt=0)
    provenance: ManifestProvenance
    decisions: list[ImportDecision]

    @field_validator("schema_version")
    @classmethod
    def validate_schema_version(cls, value: int) -> int:
        if value != MANIFEST_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported manifest schema {value}; expected {MANIFEST_SCHEMA_VERSION}"
            )
        return value

    @field_validator("batch_id")
    @classmethod
    def validate_batch_id(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,63}", value):
            raise ValueError("batch_id must be a lowercase kebab-case identifier")
        return value

    @model_validator(mode="after")
    def validate_label_inventory(self) -> FoodCatalogImportManifest:
        normalized: dict[str, str] = {}
        for decision in self.decisions:
            for label in decision.source_labels:
                key = normalize_food_name(label.name)
                previous = normalized.get(key)
                if previous is not None:
                    raise ValueError(
                        f"source label {label.name!r} duplicates normalized label {previous!r}"
                    )
                normalized[key] = label.name
        if len(normalized) != self.expected_label_count:
            raise ValueError(
                "manifest label count does not match expected_label_count: "
                f"{len(normalized)} != {self.expected_label_count}"
            )
        return self


@dataclass(frozen=True)
class _CatalogSnapshot:
    foods: list[FoodItem]
    by_id: dict[str, FoodItem]
    names: dict[str, set[str]]
    canonical_names: dict[str, set[str]]


def load_food_catalog_manifest(path: Path) -> FoodCatalogImportManifest:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return FoodCatalogImportManifest.model_validate(raw)
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        raise FoodCatalogImportError(f"Invalid food catalog manifest: {exc}") from exc


def manifest_sha256(manifest: FoodCatalogImportManifest) -> str:
    payload = manifest.model_dump(mode="json")
    return _sha256(payload)


def _sha256(payload: object) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _language_for(value: str, explicit: str | None) -> str | None:
    if explicit:
        return explicit
    if re.search(r"[А-Яа-яЁё]", value):
        return "ru"
    if re.search(r"[A-Za-z]", value):
        return "en"
    return None


def _alias_payloads(decision: ImportDecision) -> list[dict[str, str | None]]:
    if decision.create is None:
        extra_aliases: list[AliasSpec] = []
        canonical = None
    else:
        extra_aliases = decision.create.extra_aliases
        canonical = normalize_food_name(decision.create.canonical_name)

    aliases: dict[str, dict[str, str | None]] = {}
    for label in decision.source_labels:
        normalized = normalize_food_name(label.name)
        if normalized == canonical:
            continue
        aliases[normalized] = {
            "alias": label.name,
            "normalized_alias": normalized,
            "language": _language_for(label.name, label.language),
        }
    for alias in extra_aliases:
        normalized = normalize_food_name(alias.alias)
        if normalized == canonical:
            continue
        aliases[normalized] = {
            "alias": alias.alias,
            "normalized_alias": normalized,
            "language": _language_for(alias.alias, alias.language),
        }
    return [aliases[key] for key in sorted(aliases)]


def _create_policy_blocks(spec: CreateFoodSpec) -> list[str]:
    blocks: list[str] = []
    validation = spec.validation
    if validation.kind == "pending_usda":
        blocks.append("USDA validation is still pending")
    if spec.nutrition is None:
        blocks.append("complete per-100 g nutrition is required")
    if spec.source is None or not spec.source_reference:
        blocks.append("source and source_reference are required")

    if spec.state == FoodState.PACKAGED:
        if validation.kind != "workbook_packaged":
            blocks.append("packaged workbook foods require workbook_packaged validation")
        if spec.source != FoodSource.MANUAL:
            blocks.append("packaged workbook foods must use source=manual")
        if spec.source_reference and not spec.source_reference.startswith("workbook:"):
            blocks.append("packaged workbook source_reference must start with workbook:")
        if spec.confidence != Decimal("0.800"):
            blocks.append("packaged workbook confidence must be 0.800")
        return blocks

    if spec.state == FoodState.GENERIC and spec.language != "en":
        blocks.append("generic canonical names must use language=en")

    if validation.kind == "usda":
        if spec.source != FoodSource.USDA:
            blocks.append("USDA-validated foods must use source=usda")
        if spec.source_reference and not spec.source_reference.startswith("usda:"):
            blocks.append("USDA source_reference must start with usda:")
        if validation.source_reference != spec.source_reference:
            blocks.append("USDA validation and food source references must match")
    elif validation.kind == "documented_authoritative":
        if spec.source != FoodSource.MANUAL:
            blocks.append("documented authoritative foods must use source=manual")
        if not validation.source_reference or not validation.reviewer_note:
            blocks.append(
                "documented authoritative validation requires a source reference and reviewer note"
            )
        if validation.source_reference != spec.source_reference:
            blocks.append("documented validation and food source references must match")
        if spec.source_reference and spec.source_reference.startswith("workbook:"):
            blocks.append("a workbook reference is not authoritative for a generic food")
    elif validation.kind not in {"pending_usda", "usda", "documented_authoritative"}:
        blocks.append("non-packaged foods require USDA or documented authoritative validation")
    return blocks


class FoodCatalogImportService:
    async def validate_usda(
        self,
        manifest: FoodCatalogImportManifest,
        provider: UsdaFoodDataProvider,
    ) -> dict[str, object]:
        searches: list[dict[str, object]] = []
        issues: list[dict[str, object]] = []
        for index, decision in enumerate(manifest.decisions):
            if decision.action != "create" or decision.create is None:
                continue
            policy_blocks = _create_policy_blocks(decision.create)
            if policy_blocks:
                issues.append(
                    {
                        "decision_index": index,
                        "canonical_name": decision.create.canonical_name,
                        "reasons": policy_blocks,
                    }
                )
            validation = decision.create.validation
            if validation.kind != "pending_usda":
                continue
            query = validation.query or decision.create.canonical_name
            candidates = await provider.search(query)
            searches.append(
                {
                    "decision_index": index,
                    "canonical_name": decision.create.canonical_name,
                    "query": query,
                    "candidates": [candidate.model_dump() for candidate in candidates],
                }
            )
        return {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "batch_id": manifest.batch_id,
            "manifest_sha256": manifest_sha256(manifest),
            "searches": searches,
            "issues": issues,
            "ready_for_preview": not issues,
        }

    async def preview(
        self,
        session: AsyncSession,
        manifest: FoodCatalogImportManifest,
        *,
        lock: bool = False,
    ) -> dict[str, object]:
        snapshot = await self._snapshot(session, lock=lock)
        creates: list[dict[str, object]] = []
        aliases: list[dict[str, object]] = []
        exclusions: list[dict[str, object]] = []
        noops: list[dict[str, object]] = []
        conflicts: list[dict[str, object]] = []
        blocked: list[dict[str, object]] = []
        planned_names: dict[str, str] = {}

        for index, decision in enumerate(manifest.decisions):
            if decision.action == "exclude":
                exclusions.append(
                    {
                        "decision_index": index,
                        "labels": [label.name for label in decision.source_labels],
                        "reason": decision.reason,
                    }
                )
                continue
            if decision.action == "create":
                self._preview_create(
                    snapshot,
                    index,
                    decision,
                    creates=creates,
                    noops=noops,
                    conflicts=conflicts,
                    blocked=blocked,
                    planned_names=planned_names,
                )
                continue
            self._preview_alias(
                snapshot,
                index,
                decision,
                aliases=aliases,
                noops=noops,
                conflicts=conflicts,
                planned_names=planned_names,
            )

        report: dict[str, object] = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "batch_id": manifest.batch_id,
            "manifest_sha256": manifest_sha256(manifest),
            "creates": creates,
            "aliases": aliases,
            "exclusions": exclusions,
            "noops": noops,
            "conflicts": conflicts,
            "blocked": blocked,
            "counts": {
                "creates": len(creates),
                "aliases": len(aliases),
                "exclusions": len(exclusions),
                "noops": len(noops),
                "conflicts": len(conflicts),
                "blocked": len(blocked),
            },
        }
        report["plan_hash"] = _sha256(report)
        return report

    async def apply(
        self,
        session: AsyncSession,
        manifest: FoodCatalogImportManifest,
        *,
        expected_plan_hash: str,
        actor_telegram_id: int,
    ) -> dict[str, object]:
        actor = (
            await session.execute(
                select(User)
                .where(User.telegram_user_id == actor_telegram_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if (
            actor is None
            or not actor.is_active
            or actor.role not in {UserRole.ADMIN, UserRole.MEMBER}
        ):
            raise FoodCatalogImportError(
                "apply requires an active admin or member Telegram user"
            )

        report = await self.preview(session, manifest, lock=True)
        if report["plan_hash"] != expected_plan_hash:
            raise StaleFoodCatalogPlanError(
                "plan hash is stale; run preview again against the current database"
            )
        if report["conflicts"] or report["blocked"]:
            raise FoodCatalogImportConflictError(
                "import has conflicts or blocked decisions and cannot be applied"
            )

        created_ids: list[str] = []
        added_alias_ids: list[str] = []
        for item in report["creates"]:
            decision = manifest.decisions[item["decision_index"]]
            spec = decision.create
            if spec is None or spec.nutrition is None or spec.source is None:
                raise FoodCatalogImportConflictError("create plan is incomplete")
            nutrition = spec.nutrition
            food = FoodItem(
                canonical_name=spec.canonical_name,
                language=spec.language,
                category=spec.category,
                emoji=spec.emoji,
                state=spec.state,
                kcal_per_100g=nutrition.kcal_per_100g,
                protein_per_100g=nutrition.protein_per_100g,
                fat_per_100g=nutrition.fat_per_100g,
                carbs_per_100g=nutrition.carbs_per_100g,
                fiber_per_100g=nutrition.fiber_per_100g,
                sugar_per_100g=nutrition.sugar_per_100g,
                saturated_fat_per_100g=nutrition.saturated_fat_per_100g,
                salt_per_100g=nutrition.salt_per_100g,
                sodium_mg_per_100g=nutrition.sodium_mg_per_100g,
                source=spec.source,
                source_reference=spec.source_reference,
                confidence=spec.confidence,
                is_ambiguous=False,
                notes=self._notes(manifest, decision, spec),
                created_by=actor.id,
            )
            for alias_data in item["aliases"]:
                food.aliases.append(
                    FoodAlias(
                        alias=alias_data["alias"],
                        normalized_alias=alias_data["normalized_alias"],
                        language=alias_data["language"],
                        is_default=False,
                        is_ambiguous=False,
                    )
                )
            session.add(food)
            await session.flush()
            created_ids.append(str(food.id))

        for item in report["aliases"]:
            target_food = await session.get(
                FoodItem, uuid.UUID(item["target_food_id"])
            )
            if target_food is None:
                raise FoodCatalogImportConflictError(
                    "alias target disappeared during apply"
                )
            alias = FoodAlias(
                food_item_id=target_food.id,
                alias=item["alias"],
                normalized_alias=item["normalized_alias"],
                language=item["language"],
                is_default=False,
                is_ambiguous=False,
            )
            if "aliases" not in sa_inspect(target_food).unloaded:
                target_food.aliases.append(alias)
            else:
                session.add(alias)
            await session.flush()
            added_alias_ids.append(str(alias.id))

        return {
            **report,
            "applied": {
                "created_food_ids": created_ids,
                "added_alias_ids": added_alias_ids,
            },
        }

    async def _snapshot(
        self, session: AsyncSession, *, lock: bool
    ) -> _CatalogSnapshot:
        query = select(FoodItem).options(selectinload(FoodItem.aliases))
        if lock:
            query = query.with_for_update()
        foods = (await session.execute(query)).scalars().unique().all()
        if lock:
            await session.execute(select(FoodAlias.id).with_for_update())
        names: dict[str, set[str]] = {}
        canonical_names: dict[str, set[str]] = {}
        by_id = {str(food.id): food for food in foods}
        for food in foods:
            food_id = str(food.id)
            canonical = normalize_food_name(food.canonical_name)
            canonical_names.setdefault(canonical, set()).add(food_id)
            names.setdefault(canonical, set()).add(food_id)
            for alias in food.aliases:
                names.setdefault(alias.normalized_alias, set()).add(food_id)
        return _CatalogSnapshot(
            foods=foods,
            by_id=by_id,
            names=names,
            canonical_names=canonical_names,
        )

    def _preview_create(
        self,
        snapshot: _CatalogSnapshot,
        index: int,
        decision: ImportDecision,
        *,
        creates: list[dict[str, object]],
        noops: list[dict[str, object]],
        conflicts: list[dict[str, object]],
        blocked: list[dict[str, object]],
        planned_names: dict[str, str],
    ) -> None:
        spec = decision.create
        if spec is None:
            blocked.append({"decision_index": index, "reason": "missing create data"})
            return
        policy_blocks = _create_policy_blocks(spec)
        if policy_blocks:
            blocked.append(
                {
                    "decision_index": index,
                    "canonical_name": spec.canonical_name,
                    "reasons": policy_blocks,
                }
            )
            return

        canonical = normalize_food_name(spec.canonical_name)
        aliases = _alias_payloads(decision)
        existing_by_reference = [
            food
            for food in snapshot.foods
            if normalize_food_name(food.canonical_name) == canonical
            and food.source_reference == spec.source_reference
        ]
        if len(existing_by_reference) == 1:
            existing = existing_by_reference[0]
            if existing.is_archived:
                conflicts.append(
                    {
                        "decision_index": index,
                        "canonical_name": spec.canonical_name,
                        "reason": "matching idempotent create is archived",
                        "food_ids": [str(existing.id)],
                    }
                )
                return
            expected_names = {canonical, *(alias["normalized_alias"] for alias in aliases)}
            wrong_owners = {
                owner
                for name in expected_names
                for owner in snapshot.names.get(name, set())
                if owner != str(existing.id)
            }
            if wrong_owners:
                conflicts.append(
                    {
                        "decision_index": index,
                        "canonical_name": spec.canonical_name,
                        "reason": "idempotent create aliases are owned by another food",
                        "food_ids": sorted(wrong_owners),
                    }
                )
            else:
                noops.append(
                    {
                        "decision_index": index,
                        "action": "create",
                        "canonical_name": spec.canonical_name,
                        "food_id": str(existing.id),
                        "reason": "food with the same canonical name and source already exists",
                    }
                )
            return
        if len(existing_by_reference) > 1:
            conflicts.append(
                {
                    "decision_index": index,
                    "canonical_name": spec.canonical_name,
                    "reason": "multiple foods have the same canonical name and source reference",
                    "food_ids": sorted(str(food.id) for food in existing_by_reference),
                }
            )
            return

        reserved = [canonical, *(alias["normalized_alias"] for alias in aliases)]
        collision_ids = {
            food_id for name in reserved for food_id in snapshot.names.get(name, set())
        }
        planned_collisions = {
            name: planned_names[name] for name in reserved if name in planned_names
        }
        if collision_ids or planned_collisions:
            conflicts.append(
                {
                    "decision_index": index,
                    "canonical_name": spec.canonical_name,
                    "reason": "create name or alias collides with the catalog or import plan",
                    "food_ids": sorted(collision_ids),
                    "planned_collisions": planned_collisions,
                }
            )
            return
        for name in reserved:
            planned_names[name] = spec.canonical_name
        creates.append(
            {
                "decision_index": index,
                "canonical_name": spec.canonical_name,
                "source": spec.source.value if spec.source else None,
                "source_reference": spec.source_reference,
                "aliases": aliases,
            }
        )

    def _preview_alias(
        self,
        snapshot: _CatalogSnapshot,
        index: int,
        decision: ImportDecision,
        *,
        aliases: list[dict[str, object]],
        noops: list[dict[str, object]],
        conflicts: list[dict[str, object]],
        planned_names: dict[str, str],
    ) -> None:
        target = decision.target
        if target is None:
            conflicts.append({"decision_index": index, "reason": "missing alias target"})
            return
        target_ids = snapshot.canonical_names.get(
            normalize_food_name(target.canonical_name), set()
        )
        candidates = [snapshot.by_id[food_id] for food_id in sorted(target_ids)]
        if target.source_reference is not None:
            candidates = [
                food
                for food in candidates
                if food.source_reference == target.source_reference
            ]
        if len(candidates) != 1:
            conflicts.append(
                {
                    "decision_index": index,
                    "target": target.model_dump(mode="json"),
                    "reason": "alias target did not resolve to exactly one food",
                    "food_ids": sorted(str(food.id) for food in candidates),
                }
            )
            return
        target_food = candidates[0]
        if target_food.is_archived:
            conflicts.append(
                {
                    "decision_index": index,
                    "target_food_id": str(target_food.id),
                    "reason": "alias target is archived",
                }
            )
            return

        target_id = str(target_food.id)
        target_names = {
            normalize_food_name(target_food.canonical_name),
            *(alias.normalized_alias for alias in target_food.aliases),
        }
        for alias_data in _alias_payloads(decision):
            normalized = alias_data["normalized_alias"]
            if normalized in target_names:
                noops.append(
                    {
                        "decision_index": index,
                        "action": "add_alias",
                        "alias": alias_data["alias"],
                        "target_food_id": target_id,
                        "reason": "alias already belongs to the target",
                    }
                )
                continue
            other_owners = snapshot.names.get(normalized, set()) - {target_id}
            planned_owner = planned_names.get(normalized)
            if other_owners or planned_owner:
                conflicts.append(
                    {
                        "decision_index": index,
                        "alias": alias_data["alias"],
                        "reason": "alias is already owned by another food or planned action",
                        "food_ids": sorted(other_owners),
                        "planned_owner": planned_owner,
                    }
                )
                continue
            planned_names[normalized] = target_food.canonical_name
            aliases.append(
                {
                    "decision_index": index,
                    "target_food_id": target_id,
                    "target_canonical_name": target_food.canonical_name,
                    **alias_data,
                }
            )

    @staticmethod
    def _notes(
        manifest: FoodCatalogImportManifest,
        decision: ImportDecision,
        spec: CreateFoodSpec,
    ) -> str:
        parts = [
            f"Imported from reviewed batch {manifest.batch_id}.",
            decision.reason,
        ]
        if spec.reviewer_note:
            parts.append(spec.reviewer_note)
        return " ".join(parts)
