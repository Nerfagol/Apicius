"""Same-origin page documents shared by the legacy and React frontends.

Only registered DTO fields cross this boundary. Relationship access uses loaded
state, so serialization cannot trigger SQL or walk bidirectional ORM graphs.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from uuid import UUID

from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.engine import Row
from starlette.templating import Jinja2Templates

from app.config import Settings
from app.models.food_reviews import FoodReviewMessage, FoodReviewProposal, FoodReviewRun
from app.models.foods import FoodAlias, FoodItem
from app.models.integrations import FatSecretExport, TelegramChannelPost
from app.models.recipes import RecipeFamily, RecipeIngredient, RecipeVersion
from app.models.telegram import TelegramOutbox, TelegramRecipeSession
from app.models.users import User
from app.services.fatsecret_exporter import fatsecret_diary_url

PAGE_MEDIA_TYPE = "application/vnd.kbju.page+json"
REACT_INDEX = Path(__file__).parent / "static" / "react" / "index.html"
PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Accept"}

# No model inspection or generic ORM/dataclass conversion is permitted here.
FIELDS = {
    FoodItem: (
        "id canonical_name language category emoji state kcal_per_100g "
        "protein_per_100g fat_per_100g carbs_per_100g fiber_per_100g sugar_per_100g "
        "saturated_fat_per_100g salt_per_100g sodium_mg_per_100g source "
        "source_reference fatsecret_food_id fatsecret_serving_id confidence "
        "is_ambiguous is_archived archived_at notes created_at updated_at "
        "superseded_by_food_item_id"
    ),
    FoodAlias: "id food_item_id alias language is_default is_ambiguous",
    RecipeFamily: (
        "id title category description is_archived cover_image_source "
        "cover_image_updated_at created_at updated_at"
    ),
    RecipeVersion: (
        "id recipe_family_id version_number content_revision parent_version_id title "
        "final_weight_g comment total_kcal total_protein_g total_fat_g total_carbs_g "
        "total_fiber_g kcal_per_100g protein_per_100g fat_per_100g carbs_per_100g "
        "fiber_per_100g status created_at updated_at"
    ),
    RecipeIngredient: (
        "id recipe_version_id food_item_id raw_text resolved_name mass_g "
        "kcal_contribution protein_contribution_g fat_contribution_g "
        "carbs_contribution_g fiber_contribution_g include_in_calculation "
        "needs_clarification clarification_reason sort_order"
    ),
    User: "id telegram_user_id username display_name role is_active created_at",
    FatSecretExport: (
        "id recipe_version_id content_revision status fatsecret_food_id error_message "
        "created_at updated_at"
    ),
    TelegramChannelPost: "id recipe_version_id synced_content_revision posted_at",
    TelegramOutbox: "id status attempts last_error created_at updated_at",
    TelegramRecipeSession: "id state draft_recipe_version_id updated_at",
    FoodReviewRun: (
        "id period_key status model candidate_count proposal_count error_message "
        "started_at completed_at created_at updated_at"
    ),
    FoodReviewProposal: (
        "id run_id kind status revision source_food_ids suggested_target_id "
        "confidence reasoning warnings reviewed_at executed_at error_message "
        "created_at updated_at"
    ),
    FoodReviewMessage: "id role content created_at",
}
DTO_FIELDS = {
    "app.web.routes.DraftFormState": (
        "final_weight_g cooking_instructions ingredients errors error_items title "
        "category tags planning_labels cover_token"
    ),
    "app.web.routes.DraftIngredientRow": (
        "food_item_id raw_text mass_g ingredient_source fatsecret_candidate_token "
        "fatsecret_candidate"
    ),
    "app.services.fatsecret_food_import.FatSecretFoodCandidate": (
        "food_id serving_id canonical_name food_name brand_name food_type "
        "subcategories serving_description serving_amount_g region kcal_per_100g "
        "protein_per_100g fat_per_100g carbs_per_100g fiber_per_100g sugar_per_100g "
        "saturated_fat_per_100g sodium_mg_per_100g"
    ),
    "app.services.recipe_comparison.RecipeMetricComparison": (
        "label unit left right delta precision"
    ),
    "app.services.recipe_comparison.RecipeIngredientComparison": (
        "name left_mass_g right_mass_g delta_g change"
    ),
    "app.services.recipe_comparison.RecipeVersionComparison": "left right metrics ingredients",
    "app.services.food_integrity.FoodUsage": (
        "ingredient_rows recipe_versions recipe_families label_photos "
        "active_telegram_sessions total_references"
    ),
    "app.schemas.llm.ParsedRecipeIngredient": "raw_name mass_g unit_detected confidence",
}
SAFE_SETTINGS = (
    "app_base_url app_timezone telegram_update_mode telegram_bot_username "
    "telegram_webhook_url enable_fatsecret_autocomplete "
    "enable_fatsecret_create_custom_food enable_open_food_facts_search "
    "enable_usda_search fatsecret_region fatsecret_language food_review_enabled "
    "food_review_day food_review_hour"
)
SECRET_FIELDS = (
    "secret_key database_url telegram_bot_token telegram_webhook_secret "
    "gemini_api_key usda_api_key fatsecret_consumer_key fatsecret_consumer_secret "
    "fatsecret_profile_auth_token fatsecret_profile_auth_secret "
    "fatsecret_client_id fatsecret_client_secret fatsecret_user_auths_json"
)


def wants_page(request) -> bool:
    for item in request.headers.get("accept", "").split(","):
        parts = [part.strip() for part in item.split(";")]
        if parts[0] != PAGE_MEDIA_TYPE:
            continue
        try:
            quality = next((float(part[2:]) for part in parts[1:] if part.startswith("q=")), 1)
        except ValueError:
            continue
        if 0 < quality <= 1:
            return True
    return False


def capabilities(settings: Settings) -> dict:
    return {
        "label_scan": bool(settings.gemini_api_key),
        "recipe_image": bool(settings.gemini_api_key),
        "telegram": bool(settings.telegram_bot_token and settings.telegram_private_channel_id),
        "fatsecret_export": bool(
            settings.fatsecret_consumer_key and settings.fatsecret_consumer_secret
        ),
        "fatsecret_lookup": bool(
            settings.enable_fatsecret_autocomplete
            and (
                (settings.fatsecret_client_id and settings.fatsecret_client_secret)
                or (settings.fatsecret_consumer_key and settings.fatsecret_consumer_secret)
            )
        ),
        "open_food_facts": settings.enable_open_food_facts_search,
        "usda": bool(settings.enable_usda_search and settings.usda_api_key),
    }


def serialize(value, *, family_versions=True):
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (list, tuple, set, Row)):
        return [serialize(item, family_versions=family_versions) for item in value]
    if isinstance(value, dict):
        return {
            str(key): serialize(item, family_versions=family_versions)
            for key, item in value.items()
        }
    if isinstance(value, Settings):
        result = {name: serialize(getattr(value, name)) for name in SAFE_SETTINGS.split()}
        result.update(
            {
                f"{name}_configured": bool(getattr(value, name))
                for name in (
                    "telegram_bot_token",
                    "telegram_private_channel_id",
                    "gemini_api_key",
                    "fatsecret_consumer_key",
                    "fatsecret_consumer_secret",
                    "fatsecret_client_id",
                    "fatsecret_client_secret",
                )
            }
        )
        result["fatsecret_user_auth_count"] = len(value.fatsecret_user_auths)
        return result
    fields = FIELDS.get(type(value))
    if fields is not None:
        # __dict__ checks explicitly named loaded fields, never traverses arbitrary state.
        result = {
            name: serialize(value.__dict__[name])
            for name in fields.split()
            if name in value.__dict__
        }
        if isinstance(value, RecipeFamily):
            result["cover_url"] = (
                f"/recipes/{value.id}/cover?v={value.cover_image_updated_at.isoformat()}"
                if value.__dict__.get("cover_image_path")
                and value.__dict__.get("cover_image_updated_at")
                else None
            )
            if "tags" in value.__dict__:
                result["tag_names"] = value.tag_names
            if "planning_labels" in value.__dict__:
                result["planning_label_names"] = value.planning_label_names
            if family_versions and "versions" in value.__dict__:
                result["versions"] = [
                    serialize(item, family_versions=False) for item in value.versions
                ]
        if isinstance(value, RecipeVersion):
            if "ingredients" in value.__dict__:
                result["ingredients"] = serialize(value.ingredients)
            if "family" in value.__dict__:
                result["family"] = serialize(value.family, family_versions=False)
        if isinstance(value, FatSecretExport):
            result["diary_url"] = fatsecret_diary_url(value.__dict__.get("fatsecret_food_id"))
        if isinstance(value, FoodItem) and "aliases" in value.__dict__:
            result["aliases"] = serialize(value.aliases)
        return result
    fields = DTO_FIELDS.get(f"{type(value).__module__}.{type(value).__name__}")
    if fields is not None:
        return {
            name: serialize(getattr(value, name)) for name in fields.split() if hasattr(value, name)
        }
    raise TypeError(f"Unregistered page DTO: {type(value).__name__}")


def redact(value, settings):
    if isinstance(value, str):
        for name in SECRET_FIELDS.split():
            secret = getattr(settings, name)
            if secret:
                value = value.replace(secret, "[redacted]")
        for auth in settings.fatsecret_user_auths.values():
            value = value.replace(auth.auth_token, "[redacted]").replace(
                auth.auth_secret, "[redacted]"
            )
        return value
    if isinstance(value, list):
        return [redact(item, settings) for item in value]
    if isinstance(value, dict):
        return {key: redact(item, settings) for key, item in value.items()}
    return value


def _public_fields(source, names):
    if not isinstance(source, dict):
        return {}
    return {
        name: value
        for name in names.split()
        if name in source
        and (value := source[name]) is not None
        and isinstance(value, (str, bool, int, float))
    }


def _review_candidate(group):
    result = _public_fields(group, "candidate_kind")
    evidence = group.get("evidence", {})
    result["evidence"] = _public_fields(
        evidence, "normalized_name name_similarity nutrition_distance same_state same_category"
    )
    for key in ("warnings", "ambiguous_defaults"):
        if isinstance(evidence, dict) and isinstance(evidence.get(key), list):
            result["evidence"][key] = [item for item in evidence[key] if isinstance(item, str)]
    result["foods"] = []
    for food in group.get("foods", []):
        if not isinstance(food, dict):
            continue
        public = _public_fields(food, "id name category state source_type archived")
        public["nutrition_per_100g"] = _public_fields(
            food.get("nutrition_per_100g"),
            "kcal protein fat carbs fiber sugar saturated_fat salt sodium_mg",
        )
        public["aliases"] = [
            _public_fields(alias, "name normalized default ambiguous")
            for alias in food.get("aliases", [])
            if isinstance(alias, dict)
        ]
        result["foods"].append(public)
    return result


class PageTemplates(Jinja2Templates):
    def TemplateResponse(self, request, name, context, status_code=200, headers=None, **kwargs):
        private_headers = {**(headers or {}), **PRIVATE_HEADERS}
        if wants_page(request):
            data = {
                key: value
                for key, value in context.items()
                if key not in {"request", "current_user", "csrf_token"}
            }
            if name == "admin_integrations.html":
                for key, names in {
                    "heartbeat": "at",
                    "diagnostic": (
                        "ok checked_at error bot webhook_url pending_updates last_error channel "
                        "channel_membership can_post_messages"
                    ),
                }.items():
                    source = data.get(key)
                    data[key] = _public_fields(source, names) if isinstance(source, dict) else None
            if name == "admin_food_review_detail.html":
                data["candidate_groups"] = [
                    _review_candidate(group)
                    for group in data.get("candidate_groups", [])
                    if isinstance(group, dict)
                ]
            user = context.get("current_user")
            document = {
                "schema_version": 1,
                "page": Path(name).stem,
                "data": serialize(data),
                "user": {
                    key: serialize(getattr(user, key)) for key in ("id", "display_name", "role")
                }
                if user
                else None,
                "csrf_token": context.get("csrf_token"),
                "capabilities": capabilities(request.app.state.settings),
            }
            return JSONResponse(
                redact(document, request.app.state.settings),
                status_code=status_code,
                headers=private_headers,
            )
        if request.app.state.settings.frontend_engine == "react":
            if not REACT_INDEX.is_file():
                return HTMLResponse(
                    "React frontend build unavailable. Build the frontend assets first.",
                    status_code=503,
                    headers=private_headers,
                )
            return HTMLResponse(
                REACT_INDEX.read_text(encoding="utf-8"),
                status_code=status_code,
                headers=private_headers,
            )
        return super().TemplateResponse(
            request, name, context, status_code=status_code, headers=private_headers, **kwargs
        )
