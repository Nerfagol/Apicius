from __future__ import annotations

import asyncio
import hmac
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.integrations.fatsecret.client import FatSecretClient, FatSecretClientError
from app.integrations.gemini.client import GeminiRecipeParserError
from app.integrations.gemini.image_generator import RecipeImageIngredient
from app.models.food_reviews import (
    FoodReviewConversation,
    FoodReviewMessage,
    FoodReviewProposal,
    FoodReviewProposalStatus,
    FoodReviewRun,
)
from app.models.foods import (
    DEFAULT_FOOD_CATEGORY,
    DEFAULT_FOOD_EMOJI,
    FOOD_CATEGORY_OPTIONS,
    FoodAlias,
    FoodItem,
    FoodSource,
    FoodState,
)
from app.models.integrations import (
    AppSetting,
    FatSecretExport,
    LabelPhoto,
    LabelPhotoStatus,
    TelegramChannelPost,
)
from app.models.recipes import (
    DEFAULT_RECIPE_CATEGORY,
    RECIPE_CATEGORY_OPTIONS,
    RECIPE_PLANNING_LABEL_OPTIONS,
    RecipeFamily,
    RecipeIngredient,
    RecipeVersion,
    RecipeVersionStatus,
)
from app.models.telegram import (
    TelegramJobStatus,
    TelegramOutbox,
    TelegramRecipeSession,
    TelegramRecipeSessionState,
    TelegramUpdateInbox,
)
from app.models.users import User, UserRole
from app.observability import timed, timed_stage
from app.schemas.llm import NutritionLabelExtractResult, RecipeParseResult
from app.schemas.recipe_cover import RecipeCoverGenerateRequest, RecipeCoverSelectionRequest
from app.services.auth_service import (
    AuthService,
    AuthSettings,
    LoginCodeExpired,
    LoginNotAllowed,
    role_allows,
)
from app.services.fatsecret_diary import FatSecretDiaryService
from app.services.fatsecret_exporter import FatSecretExporter
from app.services.fatsecret_food_import import (
    FatSecretCandidateError,
    FatSecretFoodCandidate,
    FatSecretFoodImportService,
)
from app.services.food_integrity import FoodIntegrityService
from app.services.food_review import FoodReviewService
from app.services.food_revisions import FoodNutritionRevisionInput, FoodRevisionService
from app.services.household_export import HouseholdExportService, household_export_filename
from app.services.instructions_formatting import instruction_source_to_safe_html
from app.services.label_ocr_service import LabelOcrService
from app.services.label_photo_uploads import (
    LabelPhotoUploadError,
    LabelPhotoUploadService,
)
from app.services.recipe_comparison import RecipeComparisonService
from app.services.recipe_cover_images import (
    MAX_RECIPE_COVER_BYTES,
    RecipeCoverImageError,
    RecipeCoverImageService,
)
from app.services.recipe_organization import (
    RecipeOrganizationService,
    normalize_planning_labels,
    normalize_recipe_tags,
    split_tag_input,
)
from app.services.recipe_service import RecipeIngredientInput, RecipeService
from app.services.recipe_text_parser import RecipeTextParser
from app.services.telegram_ingress import enqueue_telegram_update
from app.services.telegram_messages import format_recipe_version_message
from app.services.telegram_outbox import (
    TelegramChannelNotConfigured,
    enqueue_channel_organization_sync,
    enqueue_channel_publish,
    queue_session_sync,
    queue_session_sync_for_version,
)
from app.services.telegram_recipe_workflow import TelegramRecipeWorkflow
from app.web.frontend import PageTemplates, wants_page

router = APIRouter()
templates = PageTemplates(directory="app/web/templates")
SESSION_COOKIE = "kbju_session"
MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def human_datetime(value: datetime | None, timezone_name: str = "Europe/London") -> str:
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    try:
        local_value = value.astimezone(ZoneInfo(timezone_name))
    except ZoneInfoNotFoundError:
        local_value = value.astimezone(ZoneInfo("UTC"))
    return (
        f"{local_value.day} {MONTH_NAMES[local_value.month - 1]} "
        f"{local_value.year}, {local_value:%H:%M}"
    )


templates.env.filters["human_datetime"] = human_datetime


@router.post("/telegram/webhook")
async def telegram_webhook(request: Request):
    settings = request.app.state.settings
    if settings.telegram_update_mode.casefold() != "webhook":
        raise HTTPException(status_code=404)
    provided_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    expected_secret = settings.telegram_webhook_secret or ""
    if not expected_secret or not hmac.compare_digest(provided_secret, expected_secret):
        raise HTTPException(status_code=403, detail="Invalid Telegram webhook secret")
    try:
        payload = await request.json()
        int(payload["update_id"])
    except (TypeError, ValueError, KeyError):
        raise HTTPException(status_code=400, detail="Invalid Telegram update") from None
    try:
        await enqueue_telegram_update(request.app.state.session_factory, payload)
    except Exception:
        raise HTTPException(
            status_code=503, detail="Telegram update could not be persisted"
        ) from None
    return {"ok": True}


async def get_session(request: Request):
    async with request.app.state.session_factory() as session:
        yield session


def auth_service_from_request(request: Request) -> AuthService:
    return AuthService(AuthSettings.from_settings(request.app.state.settings))


async def current_user_or_none(request: Request, session: AsyncSession) -> User | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    loaded = await auth_service_from_request(request).load_web_session(session, token)
    if loaded is None:
        return None
    user, _web_session = loaded
    await session.commit()
    return user


async def require_user(request: Request, session: AsyncSession = Depends(get_session)) -> User:
    user = await current_user_or_none(request, session)
    if user is None:
        next_path = AuthService.validate_return_path(
            request.url.path + (f"?{request.url.query}" if request.url.query else "")
        )
        raise HTTPException(
            status_code=303, headers={"Location": f"/login?{urlencode({'next': next_path})}"}
        )
    if (
        request.method not in {"GET", "HEAD", "OPTIONS", "TRACE"}
        and request.app.state.settings.app_env.strip().casefold() == "production"
    ):
        session_token = request.cookies.get(SESSION_COOKIE, "")
        provided_token = request.headers.get("X-CSRF-Token")
        if not provided_token:
            form = await request.form()
            provided_token = str(form.get("csrf_token") or "")
        if not auth_service_from_request(request).csrf_token_is_valid(
            session_token, provided_token
        ):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")
    return user


def require_role(required: UserRole):
    async def dependency(user: User = Depends(require_user)) -> User:
        if not role_allows(user.role, required):
            raise HTTPException(status_code=403, detail="Insufficient role")
        return user

    return dependency


def template_context(request: Request, user: User | None = None, **extra):
    context = {
        "request": request,
        "current_user": user,
        "app_timezone": request.app.state.settings.app_timezone,
    }
    if user is not None:
        session_token = request.cookies.get(SESSION_COOKIE, "")
        context["csrf_token"] = auth_service_from_request(request).csrf_token(session_token)
    context.update(extra)
    return context


def _version_redirect(version_id: uuid.UUID, **params: str) -> RedirectResponse:
    suffix = f"?{urlencode(params)}" if params else ""
    return RedirectResponse(f"/versions/{version_id}{suffix}", status_code=303)


def _redact_known_secrets(settings, value: str | None) -> str | None:
    if value is None:
        return None
    redacted = value
    for secret in (
        settings.telegram_bot_token,
        settings.telegram_webhook_secret,
        settings.gemini_api_key,
        settings.fatsecret_consumer_key,
        settings.fatsecret_consumer_secret,
    ):
        if secret:
            redacted = redacted.replace(secret, "[redacted]")
    return redacted


@dataclass
class DraftIngredientRow:
    food_item_id: uuid.UUID | None
    raw_text: str
    mass_g: str
    ingredient_source: str = "local"
    fatsecret_candidate_token: str = ""
    fatsecret_candidate: FatSecretFoodCandidate | None = None


@dataclass
class PendingRecipeIngredient:
    food_item_id: uuid.UUID | None
    raw_text: str
    mass_g: Decimal
    fatsecret_candidate: FatSecretFoodCandidate | None = None


@dataclass
class DraftFormState:
    final_weight_g: str
    cooking_instructions: str
    ingredients: list[DraftIngredientRow]
    errors: dict[str, str] = field(default_factory=dict)
    error_items: list[tuple[str, str]] = field(default_factory=list)
    title: str = ""
    category: str = DEFAULT_RECIPE_CATEGORY
    tags: str = ""
    planning_labels: list[str] = field(default_factory=list)
    cover_token: str = ""


@router.get("/", response_class=HTMLResponse)
async def dashboard(
    request: Request,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
):
    food_count = await session.scalar(
        select(func.count(FoodItem.id)).where(FoodItem.is_archived.is_(False))
    )
    recipe_count = await session.scalar(
        select(func.count(RecipeFamily.id)).where(RecipeFamily.is_archived.is_(False))
    )
    recent_families = (
        (
            await session.execute(
                select(RecipeFamily)
                .options(
                    selectinload(RecipeFamily.versions),
                    selectinload(RecipeFamily.tags),
                    selectinload(RecipeFamily.planning_labels),
                )
                .where(RecipeFamily.is_archived.is_(False))
                .order_by(
                    RecipeFamily.updated_at.desc(),
                    RecipeFamily.title.asc(),
                    RecipeFamily.id.asc(),
                )
                .limit(6)
            )
        )
        .scalars()
        .all()
    )
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        template_context(
            request,
            user,
            food_count=food_count or 0,
            recipe_count=recipe_count or 0,
            recent_families=recent_families,
        ),
    )


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, next: str = "/"):
    return templates.TemplateResponse(
        request,
        "login.html",
        template_context(request, next_path=AuthService.validate_return_path(next)),
    )


def _set_session_cookie(request: Request, response: Response, token: str) -> None:
    settings = request.app.state.settings
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=settings.web_session_ttl_days * 24 * 60 * 60,
        httponly=True,
        samesite="lax",
        secure=urlparse(settings.app_base_url).scheme == "https",
        path="/",
    )


@router.post("/login")
async def login(
    request: Request,
    code: str = Form(...),
    next: str = Form(default="/"),
    session: AsyncSession = Depends(get_session),
):
    client_address = request.client.host if request.client else "unknown"
    limiter = request.app.state.login_rate_limiter
    retry_after = await limiter.reserve_attempt(client_address)
    if retry_after:
        return templates.TemplateResponse(
            request,
            "login.html",
            template_context(
                request,
                error="Login code is invalid or expired.",
                next_path=AuthService.validate_return_path(next),
            ),
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )
    try:
        if len(code) != 6 or not code.isascii() or not code.isdigit():
            raise LoginCodeExpired("Invalid login code format")
        user = await auth_service_from_request(request).consume_login_code(session, code=code)
    except (LoginCodeExpired, LoginNotAllowed):
        retry_after = await limiter.retry_after(client_address)
        headers = {"Retry-After": str(retry_after)} if retry_after else None
        return templates.TemplateResponse(
            request,
            "login.html",
            template_context(
                request,
                error="Login code is invalid or expired.",
                next_path=AuthService.validate_return_path(next),
            ),
            status_code=429 if retry_after else 400,
            headers=headers,
        )
    await limiter.clear(client_address)
    token = await auth_service_from_request(request).create_web_session(
        session,
        user_id=user.id,
        user_agent=request.headers.get("user-agent"),
    )
    await session.commit()
    response = RedirectResponse(AuthService.validate_return_path(next), status_code=303)
    _set_session_cookie(request, response, token)
    return response


@router.get("/auth/telegram")
async def telegram_magic_login(
    request: Request,
    token: str,
    session: AsyncSession = Depends(get_session),
):
    service = auth_service_from_request(request)
    try:
        user, return_path = await service.consume_magic_link(session, token=token)
    except (LoginCodeExpired, LoginNotAllowed):
        return RedirectResponse("/login?magic=expired", status_code=303)
    existing_token = request.cookies.get(SESSION_COOKIE)
    existing = (
        await service.load_web_session(session, existing_token) if existing_token else None
    )
    if existing is not None and existing[0].id == user.id:
        session_token = existing_token
    else:
        session_token = await service.create_web_session(
            session,
            user_id=user.id,
            user_agent=request.headers.get("user-agent"),
        )
    await session.commit()
    response = RedirectResponse(return_path, status_code=303)
    _set_session_cookie(request, response, session_token)
    return response


@router.post("/logout")
async def logout(
    request: Request,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
):
    del user
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        await auth_service_from_request(request).revoke_web_session(session, token)
        await session.commit()
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.get("/foods", response_class=HTMLResponse)
async def foods_list(
    request: Request,
    view: str = "active",
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
):
    if view not in {"active", "archived", "all"}:
        view = "active"
    query = select(FoodItem).options(selectinload(FoodItem.aliases))
    if view == "active":
        query = query.where(FoodItem.is_archived.is_(False))
    elif view == "archived":
        query = query.where(FoodItem.is_archived.is_(True))
    foods = (
        (
            await session.execute(
                query.order_by(FoodItem.category, FoodItem.canonical_name)
            )
        )
        .scalars()
        .all()
    )
    return templates.TemplateResponse(
        request,
        "foods.html",
        template_context(
            request,
            user,
            foods=foods,
            states=[state.value for state in FoodState],
            sources=[source.value for source in FoodSource],
            categories=FOOD_CATEGORY_OPTIONS,
            default_category=DEFAULT_FOOD_CATEGORY,
            default_emoji=DEFAULT_FOOD_EMOJI,
            catalog_view=view,
            usage_map=await FoodIntegrityService().usage_map(
                session, [food.id for food in foods]
            ),
        ),
    )


def _validate_negotiated_food_form(request, *, name, state, nutrition, source=None):
    if not wants_page(request):
        return
    try:
        if not name.strip():
            raise ValueError("Enter a food name")
        FoodState(state)
        if source is not None:
            FoodSource(source)
        for raw in nutrition:
            if raw is None or raw == "":
                continue
            value = Decimal(raw)
            if not value.is_finite() or value < 0:
                raise ValueError("Nutrition values must be finite and non-negative")
    except (ValueError, InvalidOperation) as exc:
        raise HTTPException(
            status_code=400,
            detail="Enter a name, valid food state/source, and non-negative nutrition values",
        ) from exc


@router.post("/foods")
async def create_food(
    request: Request,
    canonical_name: str = Form(...),
    state: str = Form(...),
    category: str = Form(default=DEFAULT_FOOD_CATEGORY),
    emoji: str = Form(default=DEFAULT_FOOD_EMOJI),
    kcal_per_100g: str = Form(...),
    protein_per_100g: str = Form(...),
    fat_per_100g: str = Form(...),
    carbs_per_100g: str = Form(...),
    fiber_per_100g: str | None = Form(default=None),
    source: str = Form(...),
    language: str | None = Form(default=None),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    _validate_negotiated_food_form(
        request, name=canonical_name, state=state, source=source,
        nutrition=[kcal_per_100g, protein_per_100g, fat_per_100g, carbs_per_100g, fiber_per_100g],
    )
    item = FoodItem(
        canonical_name=canonical_name.strip(),
        language=language.strip() if language else None,
        category=category.strip() or DEFAULT_FOOD_CATEGORY,
        emoji=emoji.strip() or DEFAULT_FOOD_EMOJI,
        state=FoodState(state),
        kcal_per_100g=Decimal(kcal_per_100g),
        protein_per_100g=Decimal(protein_per_100g),
        fat_per_100g=Decimal(fat_per_100g),
        carbs_per_100g=Decimal(carbs_per_100g),
        fiber_per_100g=Decimal(fiber_per_100g) if fiber_per_100g else None,
        source=FoodSource(source),
        confidence=Decimal("1.000") if source != FoodSource.SEED.value else Decimal("0.900"),
        created_by=user.id,
    )
    session.add(item)
    await session.commit()
    return RedirectResponse(f"/foods/{item.id}", status_code=303)


@router.get("/foods/{food_id}", response_class=HTMLResponse)
async def food_detail(
    request: Request,
    food_id: uuid.UUID,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
):
    food = await _get_food(session, food_id)
    integrity = FoodIntegrityService()
    predecessor = (
        await session.execute(
            select(FoodItem).where(FoodItem.superseded_by_food_item_id == food.id)
        )
    ).scalar_one_or_none()
    successor = (
        await session.get(FoodItem, food.superseded_by_food_item_id)
        if food.superseded_by_food_item_id is not None
        else None
    )
    targets = (
        await session.execute(
            select(FoodItem)
            .where(FoodItem.id != food.id, FoodItem.is_archived.is_(False))
            .order_by(FoodItem.canonical_name)
        )
    ).scalars().all()
    return templates.TemplateResponse(
        request,
        "food_detail.html",
        template_context(
            request,
            user,
            food=food,
            predecessor=predecessor,
            successor=successor,
            states=[state.value for state in FoodState],
            categories=FOOD_CATEGORY_OPTIONS,
            default_category=DEFAULT_FOOD_CATEGORY,
            default_emoji=DEFAULT_FOOD_EMOJI,
            usage=await integrity.usage(session, food.id),
            recipe_links=await integrity.recipe_links(session, food.id),
            merge_targets=targets,
            error=request.query_params.get("error"),
            notice=request.query_params.get("notice"),
        ),
    )


@router.post("/foods/{food_id}")
async def update_food(
    request: Request,
    food_id: uuid.UUID,
    canonical_name: str = Form(...),
    state: str = Form(...),
    category: str = Form(default=DEFAULT_FOOD_CATEGORY),
    emoji: str = Form(default=DEFAULT_FOOD_EMOJI),
    kcal_per_100g: str = Form(...),
    protein_per_100g: str = Form(...),
    fat_per_100g: str = Form(...),
    carbs_per_100g: str = Form(...),
    fiber_per_100g: str | None = Form(default=None),
    is_ambiguous: bool = Form(default=False),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    _validate_negotiated_food_form(
        request, name=canonical_name, state=state,
        nutrition=[kcal_per_100g, protein_per_100g, fat_per_100g, carbs_per_100g, fiber_per_100g],
    )
    food = await FoodRevisionService().latest_revision(session, food_id, lock=True)
    submitted_nutrition = {
        "kcal_per_100g": Decimal(kcal_per_100g),
        "protein_per_100g": Decimal(protein_per_100g),
        "fat_per_100g": Decimal(fat_per_100g),
        "carbs_per_100g": Decimal(carbs_per_100g),
        "fiber_per_100g": Decimal(fiber_per_100g) if fiber_per_100g else None,
    }
    nutrition_changed = any(
        getattr(food, field_name) != value
        for field_name, value in submitted_nutrition.items()
    )
    if nutrition_changed:
        food = await FoodRevisionService().create_revision(
            session,
            source_food_item_id=food.id,
            nutrition=FoodNutritionRevisionInput(
                **submitted_nutrition,
                replace_optional_fields=frozenset({"fiber_per_100g"}),
                source=FoodSource.MANUAL,
                source_reference="web_food_revision",
                confidence=Decimal("1.000"),
                notes="Created from a web catalogue nutrition correction.",
            ),
            actor_id=user.id,
        )
    food.canonical_name = canonical_name.strip()
    food.state = FoodState(state)
    food.category = category.strip() or DEFAULT_FOOD_CATEGORY
    food.emoji = emoji.strip() or DEFAULT_FOOD_EMOJI
    food.is_ambiguous = is_ambiguous
    await session.commit()
    return RedirectResponse(f"/foods/{food.id}", status_code=303)


@router.post("/foods/{food_id}/aliases")
async def add_food_alias(
    food_id: uuid.UUID,
    alias: str = Form(...),
    language: str | None = Form(default=None),
    is_default: bool = Form(default=False),
    is_ambiguous: bool = Form(default=False),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    try:
        await FoodIntegrityService().add_alias(
            session,
            food_id=food_id,
            alias_text=alias,
            language=language,
            is_default=is_default,
            is_ambiguous=is_ambiguous,
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        return RedirectResponse(
            f"/foods/{food_id}?{urlencode({'error': str(exc)})}", status_code=303
        )
    return RedirectResponse(f"/foods/{food_id}", status_code=303)


@router.post("/foods/{food_id}/archive")
async def archive_food(
    food_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    await FoodIntegrityService().archive(session, food_id, actor_id=user.id)
    await session.commit()
    return RedirectResponse(f"/foods/{food_id}?notice=Food+archived", status_code=303)


@router.post("/foods/{food_id}/restore")
async def restore_food(
    food_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    del user
    try:
        await FoodIntegrityService().restore(session, food_id)
    except ValueError as exc:
        await session.rollback()
        return RedirectResponse(
            f"/foods/{food_id}?{urlencode({'error': str(exc)})}", status_code=303
        )
    await session.commit()
    return RedirectResponse(f"/foods/{food_id}?notice=Food+restored", status_code=303)


@router.post("/foods/{food_id}/delete")
async def delete_food_permanently(
    food_id: uuid.UUID,
    confirm_name: str = Form(...),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    del user
    food = await _get_food(session, food_id)
    if confirm_name.strip() != food.canonical_name:
        return RedirectResponse(
            f"/foods/{food_id}?error=Confirmation+name+did+not+match", status_code=303
        )
    try:
        await FoodIntegrityService().delete_unused(session, food_id)
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        return RedirectResponse(
            f"/foods/{food_id}?{urlencode({'error': str(exc)})}", status_code=303
        )
    return RedirectResponse("/foods?view=archived", status_code=303)


@router.post("/foods/{food_id}/merge")
async def merge_food(
    food_id: uuid.UUID,
    target_food_id: uuid.UUID = Form(...),
    confirm_name: str = Form(...),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    source = await _get_food(session, food_id)
    if confirm_name.strip() != source.canonical_name:
        return RedirectResponse(
            f"/foods/{food_id}?error=Confirmation+name+did+not+match", status_code=303
        )
    try:
        target = await FoodIntegrityService().merge(
            session,
            source_ids=[food_id],
            target_id=target_food_id,
            actor_id=user.id,
        )
        await session.commit()
    except (ValueError, LookupError, IntegrityError) as exc:
        await session.rollback()
        return RedirectResponse(
            f"/foods/{food_id}?{urlencode({'error': str(exc)})}", status_code=303
        )
    return RedirectResponse(
        f"/foods/{target.id}?notice=Duplicate+merged", status_code=303
    )


@router.post("/foods/{food_id}/aliases/{alias_id}")
async def update_food_alias(
    food_id: uuid.UUID,
    alias_id: uuid.UUID,
    alias: str = Form(...),
    language: str | None = Form(default=None),
    is_default: bool = Form(default=False),
    is_ambiguous: bool = Form(default=False),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    del user
    item = await session.get(FoodAlias, alias_id)
    if item is None or item.food_item_id != food_id:
        raise HTTPException(status_code=404)
    try:
        await FoodIntegrityService().update_alias(
            session,
            alias_id,
            alias_text=alias,
            language=language,
            is_default=is_default,
            is_ambiguous=is_ambiguous,
        )
        await session.commit()
    except (ValueError, IntegrityError) as exc:
        await session.rollback()
        return RedirectResponse(
            f"/foods/{food_id}?{urlencode({'error': str(exc)})}", status_code=303
        )
    return RedirectResponse(f"/foods/{food_id}", status_code=303)


@router.post("/foods/{food_id}/aliases/{alias_id}/delete")
async def delete_food_alias(
    food_id: uuid.UUID,
    alias_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    del user
    alias = await session.get(FoodAlias, alias_id)
    if alias is None or alias.food_item_id != food_id:
        raise HTTPException(status_code=404)
    await session.delete(alias)
    await session.commit()
    return RedirectResponse(f"/foods/{food_id}", status_code=303)


async def _owned_telegram_session(
    session: AsyncSession,
    session_id: uuid.UUID,
    user: User,
) -> TelegramRecipeSession:
    recipe_session = await session.get(TelegramRecipeSession, session_id)
    if recipe_session is None:
        raise HTTPException(status_code=404)
    if user.telegram_user_id is None or recipe_session.telegram_user_id != user.telegram_user_id:
        raise HTTPException(status_code=403, detail="This Telegram recipe belongs to another user")
    return recipe_session


def _require_current_food_handoff(
    recipe_session: TelegramRecipeSession, ingredient_index: int
) -> None:
    pending = recipe_session.pending_data or {}
    current_index = pending.get("pending_ingredient_index")
    allowed_states = {
        TelegramRecipeSessionState.NEEDS_CLARIFICATION,
        TelegramRecipeSessionState.NEEDS_FOOD_MATCH,
        TelegramRecipeSessionState.NEEDS_LABEL_PHOTO,
        TelegramRecipeSessionState.NEEDS_LABEL_REVIEW,
        TelegramRecipeSessionState.UNRESOLVED,
    }
    if recipe_session.state not in allowed_states or current_index != ingredient_index:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "This food handoff is no longer current.",
                "workflow_state": recipe_session.state.value,
                "current_ingredient_index": current_index,
            },
        )


@router.get(
    "/telegram/sessions/{session_id}/ingredients/{ingredient_index}/resolve",
    response_class=HTMLResponse,
)
async def telegram_food_resolver(
    request: Request,
    session_id: uuid.UUID,
    ingredient_index: int,
    resolved: bool = False,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    recipe_session = await _owned_telegram_session(session, session_id, user)
    if not resolved:
        _require_current_food_handoff(recipe_session, ingredient_index)
    try:
        parsed = RecipeParseResult.model_validate(recipe_session.parsed_json)
        ingredient = parsed.ingredients[ingredient_index]
    except (IndexError, TypeError, ValueError):
        raise HTTPException(status_code=404, detail="Recipe ingredient was not found") from None
    foods = (
        await session.execute(
            select(FoodItem)
            .where(FoodItem.is_archived.is_(False))
            .order_by(FoodItem.category, FoodItem.canonical_name)
        )
    ).scalars().all()
    bot_username = (request.app.state.settings.telegram_bot_username or "").lstrip("@")
    return templates.TemplateResponse(
        request,
        "telegram_food_resolver.html",
        template_context(
            request,
            user,
            recipe_session=recipe_session,
            ingredient=ingredient,
            ingredient_index=ingredient_index,
            foods=foods,
            resolved=resolved,
            bot_url=f"https://t.me/{bot_username}" if bot_username else None,
        ),
    )


@router.post("/telegram/sessions/{session_id}/ingredients/{ingredient_index}/resolve")
async def resolve_telegram_food(
    request: Request,
    session_id: uuid.UUID,
    ingredient_index: int,
    choice: str = Form(...),
    food_item_id: str | None = Form(default=None),
    fatsecret_candidate_token: str | None = Form(default=None),
    manual_name: str | None = Form(default=None),
    manual_kcal: str | None = Form(default=None),
    manual_protein: str | None = Form(default=None),
    manual_fat: str | None = Form(default=None),
    manual_carbs: str | None = Form(default=None),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    recipe_session = await _owned_telegram_session(session, session_id, user)
    _require_current_food_handoff(recipe_session, ingredient_index)
    try:
        if choice == "local":
            selected_food_id = uuid.UUID(food_item_id or "")
            selected_food = await session.get(FoodItem, selected_food_id)
            if selected_food is None or selected_food.is_archived:
                raise ValueError("Choose a local food")
        elif choice == "fatsecret":
            import_service = _fatsecret_import_service(request)
            candidate = import_service.unsign(fatsecret_candidate_token or "")
            food = await import_service.resolve_food(session, candidate, created_by=user.id)
            selected_food_id = food.id
        elif choice == "manual":
            values = {
                "kcal": Decimal(manual_kcal or ""),
                "protein": Decimal(manual_protein or ""),
                "fat": Decimal(manual_fat or ""),
                "carbs": Decimal(manual_carbs or ""),
            }
            if not (manual_name or "").strip() or any(value < 0 for value in values.values()):
                raise ValueError("Enter a name and non-negative nutrition values")
            food = FoodItem(
                canonical_name=(manual_name or "").strip(),
                state=FoodState.CUSTOM,
                category=DEFAULT_FOOD_CATEGORY,
                emoji=DEFAULT_FOOD_EMOJI,
                kcal_per_100g=values["kcal"],
                protein_per_100g=values["protein"],
                fat_per_100g=values["fat"],
                carbs_per_100g=values["carbs"],
                fiber_per_100g=Decimal("0"),
                source=FoodSource.MANUAL,
                confidence=Decimal("1"),
                created_by=user.id,
            )
            session.add(food)
            await session.flush()
            selected_food_id = food.id
        else:
            raise ValueError("Choose how to resolve this ingredient")

        result = await TelegramRecipeWorkflow(request.app.state.settings).resolve_food_from_web(
            session,
            session_id,
            telegram_user_id=recipe_session.telegram_user_id,
            ingredient_index=ingredient_index,
            food_item_id=selected_food_id,
        )
        await queue_session_sync(session, result.session)
        await session.commit()
    except (FatSecretCandidateError, InvalidOperation, ValueError) as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result.version is not None:
        return RedirectResponse(f"/versions/{result.version.id}", status_code=303)
    return RedirectResponse(
        f"/telegram/sessions/{session_id}/ingredients/{ingredient_index}/resolve?resolved=1",
        status_code=303,
    )


@router.get("/recipes", response_class=HTMLResponse)
async def recipes_list(
    request: Request,
    view: str = "active",
    cover_saved: str | None = None,
    cover_error: str | None = None,
    focus_family: str | None = None,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
):
    return await _render_recipes_page(
        request,
        user,
        session,
        view=view,
        cover_saved=cover_saved,
        cover_error=cover_error,
        focus_family=focus_family,
    )


async def _render_recipes_page(
    request: Request,
    user: User,
    session: AsyncSession,
    *,
    view: str = "active",
    cover_saved: str | None = None,
    cover_error: str | None = None,
    focus_family: str | None = None,
    status_code: int = 200,
):
    if view not in {"active", "archived", "all"}:
        view = "active"
    query = select(RecipeFamily).options(
        selectinload(RecipeFamily.versions),
        selectinload(RecipeFamily.tags),
        selectinload(RecipeFamily.planning_labels),
    )
    if view == "active":
        query = query.where(RecipeFamily.is_archived.is_(False))
    elif view == "archived":
        query = query.where(RecipeFamily.is_archived.is_(True))
    families = (
        (
            await session.execute(
                query.order_by(RecipeFamily.updated_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return templates.TemplateResponse(
        request,
        "recipes.html",
        template_context(
            request,
            user,
            families=families,
            recipe_categories=RECIPE_CATEGORY_OPTIONS,
            recipe_planning_labels=RECIPE_PLANNING_LABEL_OPTIONS,
            available_recipe_tags=sorted(
                {tag.name for family in families for tag in family.tags},
                key=str.casefold,
            ),
            default_recipe_category=DEFAULT_RECIPE_CATEGORY,
            catalog_view=view,
            gemini_image_available=bool(request.app.state.settings.gemini_api_key),
            cover_notice=(
                "Recipe image generated."
                if cover_saved == "generated"
                else "Recipe image uploaded."
                if cover_saved == "uploaded"
                else None
            ),
            cover_error_message=(
                "Gemini image generation is not configured."
                if cover_error == "unavailable"
                else "Gemini could not generate this recipe image. Try again."
                if cover_error == "generation"
                else (
                    "The image could not be uploaded. Choose a JPEG, PNG, or WebP "
                    "file up to 10 MB."
                )
                if cover_error == "upload"
                else None
            ),
            cover_focus_family=focus_family,
        ),
        status_code=status_code,
    )


def _recipe_cover_service(request: Request) -> RecipeCoverImageService:
    service = getattr(request.app.state, "recipe_cover_image_service", None)
    return service or RecipeCoverImageService(request.app.state.settings)


def _recipe_cover_redirect(
    family_id: uuid.UUID,
    *,
    view: str,
    saved: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    safe_view = view if view in {"active", "archived", "all"} else "active"
    params = {"view": safe_view, "focus_family": str(family_id)}
    if saved:
        params["cover_saved"] = saved
    if error:
        params["cover_error"] = error
    return RedirectResponse(f"/recipes?{urlencode(params)}", status_code=303)


def _fatsecret_import_service(request: Request) -> FatSecretFoodImportService:
    service = getattr(request.app.state, "fatsecret_food_import_service", None)
    return service or FatSecretFoodImportService(request.app.state.settings)


def _fatsecret_lookup_client(request: Request) -> FatSecretClient:
    client = getattr(request.app.state, "fatsecret_client", None)
    return client or FatSecretClient(settings=request.app.state.settings)


def _require_fatsecret_lookup(request: Request) -> None:
    settings = request.app.state.settings
    if not settings.enable_fatsecret_autocomplete:
        raise HTTPException(status_code=503, detail="FatSecret ingredient search is disabled")


@router.get("/api/foods/fatsecret/autocomplete")
async def fatsecret_food_autocomplete(
    request: Request,
    query: str,
    user: User = Depends(require_role(UserRole.MEMBER)),
):
    with timed_stage("web.food_autocomplete"):
        del user
        _require_fatsecret_lookup(request)
        expression = " ".join(query.split())
        if len(expression) < 3:
            raise HTTPException(status_code=400, detail="Enter at least 3 characters")
        service = _fatsecret_import_service(request)
        try:
            suggestions = await _fatsecret_lookup_client(request).autocomplete_foods(
                expression,
                max_results=5,
                region=service.lookup_region,
            )
        except FatSecretClientError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {"suggestions": suggestions, "region": service.lookup_region}


@router.get("/api/foods/fatsecret/search")
async def fatsecret_food_search(
    request: Request,
    expression: str,
    user: User = Depends(require_role(UserRole.MEMBER)),
):
    with timed_stage("web.food_search"):
        del user
        _require_fatsecret_lookup(request)
        normalized_expression = " ".join(expression.split())
        if len(normalized_expression) < 3:
            raise HTTPException(status_code=400, detail="Enter at least 3 characters")
        service = _fatsecret_import_service(request)
        try:
            foods = await _fatsecret_lookup_client(request).search_foods(
                normalized_expression,
                max_results=5,
                region=service.lookup_region,
                language=request.app.state.settings.fatsecret_language,
            )
        except FatSecretClientError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        candidates = []
        for food in foods:
            try:
                candidate = service.map_food(food)
            except FatSecretCandidateError:
                continue
            candidates.append(candidate.public_payload(service.sign(candidate)))
        return {
            "candidates": candidates,
            "expression": normalized_expression,
            "region": service.lookup_region,
        }


def _quick_food_decimal(
    payload: dict, field_name: str, *, required: bool = True
) -> Decimal | None:
    raw_value = payload.get(field_name)
    display_name = field_name.replace("_per_100g", "").replace("_", " ")
    if raw_value is None or raw_value == "":
        if required:
            raise ValueError(f"Enter {display_name} per 100 g")
        return None
    try:
        value = Decimal(str(raw_value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(
            f"Enter a valid {display_name} per 100 g"
        ) from exc
    if not value.is_finite() or value < 0:
        raise ValueError(f"{display_name.capitalize()} must be 0 or greater")
    if field_name != "kcal_per_100g" and value > 100:
        raise ValueError(f"{display_name.capitalize()} cannot exceed 100 g per 100 g")
    return value


def _quick_food_payload(food: FoodItem) -> dict[str, str]:
    return {
        "id": str(food.id),
        "name": food.canonical_name,
        "emoji": food.emoji,
        "category": food.category,
        "kcal_per_100g": str(food.kcal_per_100g),
        "protein_per_100g": str(food.protein_per_100g),
        "fat_per_100g": str(food.fat_per_100g),
        "carbs_per_100g": str(food.carbs_per_100g),
        "fiber_per_100g": str(food.fiber_per_100g or 0),
    }


@router.post("/api/foods/label-photo/extract")
async def extract_food_label_photo(
    request: Request,
    photo: UploadFile = File(...),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    with timed_stage("web.label_extract"):
        image_bytes = await photo.read(10 * 1024 * 1024 + 1)
        upload_service = LabelPhotoUploadService(request.app.state.settings)
        try:
            validated = await upload_service.validate(
                image_bytes, declared_mime_type=photo.content_type
            )
            extractor = getattr(request.app.state, "label_photo_extractor", None)
            if extractor is None:
                extractor = RecipeTextParser(request.app.state.settings)
            extraction = await extractor.extract_nutrition_label(
                validated.image_bytes, mime_type=validated.mime_type
            )
        except LabelPhotoUploadError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except GeminiRecipeParserError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        label_photo = LabelPhoto(
            id=uuid.uuid4(),
            uploaded_by=user.id,
            telegram_file_id=None,
            local_path=None,
            extracted_json=extraction.model_dump(mode="json"),
            confidence=extraction.confidence,
            status=LabelPhotoStatus.NEEDS_REVIEW,
        )
        try:
            label_photo.local_path = await upload_service.store(label_photo.id, validated)
            session.add(label_photo)
            await session.commit()
        except OSError as exc:
            await session.rollback()
            raise HTTPException(
                status_code=503, detail="The label photo could not be stored"
            ) from exc
        return {
            "label_photo_id": str(label_photo.id),
            "extraction": extraction.model_dump(mode="json"),
            "confidence": str(extraction.confidence),
            "needs_review": LabelOcrService.needs_review(extraction),
            "warnings": extraction.warnings,
        }


@router.post("/api/foods/quick-create")
async def quick_create_food(
    request: Request,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Enter product details") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Enter product details")

    mode = str(payload.get("mode") or "manual").strip().casefold()
    if mode not in {"manual", "scan"}:
        raise HTTPException(status_code=400, detail="Choose Manual or Scan label")
    name = " ".join(str(payload.get("name") or "").split())
    if not name:
        raise HTTPException(status_code=400, detail="Enter a product name")
    if len(name) > 200:
        raise HTTPException(status_code=400, detail="Product names must be 200 characters or fewer")

    try:
        kcal = _quick_food_decimal(payload, "kcal_per_100g")
        protein = _quick_food_decimal(payload, "protein_per_100g")
        fat = _quick_food_decimal(payload, "fat_per_100g")
        carbs = _quick_food_decimal(payload, "carbs_per_100g")
        fiber = _quick_food_decimal(payload, "fiber_per_100g", required=False)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    label_photo: LabelPhoto | None = None
    source = FoodSource.MANUAL
    state = FoodState.CUSTOM
    source_reference: str | None = None
    confidence = Decimal("1")
    if mode == "scan":
        try:
            label_photo_id = uuid.UUID(str(payload.get("label_photo_id") or ""))
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="Scan and review a label photo first"
            ) from exc
        label_photo = await session.get(LabelPhoto, label_photo_id)
        if label_photo is None or label_photo.uploaded_by != user.id:
            raise HTTPException(status_code=404, detail="Label photo was not found")
        if label_photo.status not in {
            LabelPhotoStatus.NEEDS_REVIEW,
            LabelPhotoStatus.EXTRACTED,
        }:
            raise HTTPException(
                status_code=409, detail="This label photo has already been reviewed"
            )
        reviewed_payload = dict(label_photo.extracted_json or {})
        reviewed_payload.update(
            {
                "food_name": name,
                "kcal_per_100g": kcal,
                "protein_per_100g": protein,
                "fat_per_100g": fat,
                "carbs_per_100g": carbs,
                "fiber_per_100g": fiber,
            }
        )
        try:
            LabelOcrService.validate_required_nutrients(
                NutritionLabelExtractResult.model_validate(reviewed_payload)
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        source = FoodSource.LABEL_PHOTO
        state = FoodState.PACKAGED
        source_reference = str(label_photo.id)
        confidence = label_photo.confidence or Decimal("0")

    food = FoodItem(
        canonical_name=name,
        category=DEFAULT_FOOD_CATEGORY,
        emoji=DEFAULT_FOOD_EMOJI,
        state=state,
        kcal_per_100g=kcal,
        protein_per_100g=protein,
        fat_per_100g=fat,
        carbs_per_100g=carbs,
        fiber_per_100g=fiber,
        source=source,
        source_reference=source_reference,
        confidence=confidence,
        created_by=user.id,
    )
    session.add(food)
    await session.flush()
    if label_photo is not None:
        label_photo.status = LabelPhotoStatus.ACCEPTED
        label_photo.linked_food_item_id = food.id
    await session.commit()
    return JSONResponse(_quick_food_payload(food), status_code=201)


@router.post("/api/foods/label-photo/{label_photo_id}/reject")
async def reject_food_label_photo(
    label_photo_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    label_photo = await session.get(LabelPhoto, label_photo_id)
    if label_photo is None or label_photo.uploaded_by != user.id:
        raise HTTPException(status_code=404, detail="Label photo was not found")
    if label_photo.status not in {
        LabelPhotoStatus.NEEDS_REVIEW,
        LabelPhotoStatus.EXTRACTED,
    }:
        raise HTTPException(
            status_code=409, detail="This label photo has already been reviewed"
        )
    label_photo.status = LabelPhotoStatus.REJECTED
    await session.commit()
    return {"status": LabelPhotoStatus.REJECTED.value}


@timed("food.web_catalogue")
async def _recipe_editor_foods(
    session: AsyncSession,
) -> tuple[list[FoodItem], list[uuid.UUID]]:
    foods = (
        (
            await session.execute(
                select(FoodItem)
                .where(FoodItem.is_archived.is_(False))
                .options(selectinload(FoodItem.aliases))
                .order_by(FoodItem.category, FoodItem.canonical_name)
            )
        )
        .scalars()
        .all()
    )
    recent_food_ids = list(
        (
            await session.execute(
                select(RecipeIngredient.food_item_id)
                .join(
                    RecipeVersion,
                    RecipeVersion.id == RecipeIngredient.recipe_version_id,
                )
                .join(FoodItem, FoodItem.id == RecipeIngredient.food_item_id)
                .where(
                    RecipeIngredient.food_item_id.is_not(None),
                    FoodItem.is_archived.is_(False),
                )
                .group_by(RecipeIngredient.food_item_id)
                .order_by(
                    func.max(RecipeVersion.updated_at).desc(),
                    func.min(FoodItem.canonical_name).asc(),
                )
                .limit(6)
            )
        ).scalars()
    )
    return foods, recent_food_ids


async def _render_new_recipe_editor(
    request: Request,
    user: User,
    session: AsyncSession,
    *,
    draft_form: DraftFormState | None = None,
    status_code: int = 200,
):
    foods, recent_food_ids = await _recipe_editor_foods(session)
    form_state = draft_form or DraftFormState(
        title="",
        category=DEFAULT_RECIPE_CATEGORY,
        final_weight_g="",
        cooking_instructions="",
        ingredients=[],
    )
    families = (
        await session.execute(
            select(RecipeFamily).options(selectinload(RecipeFamily.tags))
        )
    ).scalars().all()
    return templates.TemplateResponse(
        request,
        "recipe_new.html",
        template_context(
            request,
            user,
            editor_is_new=True,
            draft_form=form_state,
            draft_errors=form_state.errors,
            all_foods=foods,
            all_foods_map={food.id: food for food in foods},
            foods={},
            ingredient_editor_recent_food_ids=recent_food_ids,
            recipe_categories=RECIPE_CATEGORY_OPTIONS,
            default_recipe_category=DEFAULT_RECIPE_CATEGORY,
            recipe_planning_labels=RECIPE_PLANNING_LABEL_OPTIONS,
            available_recipe_tags=sorted(
                {tag.name for family in families for tag in family.tags},
                key=str.casefold,
            ),
            label_scan_available=bool(request.app.state.settings.gemini_api_key),
            recipe_image_available=(
                bool(request.app.state.settings.gemini_api_key)
                or hasattr(request.app.state, "recipe_cover_image_service")
            ),
        ),
        status_code=status_code,
    )


@router.get("/recipes/new", response_class=HTMLResponse)
async def new_recipe(
    request: Request,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    return await _render_new_recipe_editor(request, user, session)


@router.post("/recipes")
async def create_recipe(
    request: Request,
    title: str = Form(...),
    final_weight_g: str = Form(...),
    food_item_ids: list[str] = Form(...),
    raw_texts: list[str] = Form(...),
    masses_g: list[str] = Form(...),
    ingredient_sources: list[str] | None = Form(default=None),
    fatsecret_candidate_tokens: list[str] | None = Form(default=None),
    comment: str | None = Form(default=None),
    cooking_instructions: str | None = Form(default=None),
    category: str = Form(default=DEFAULT_RECIPE_CATEGORY),
    tags: str = Form(default=""),
    cover_token: str = Form(default="", max_length=1000),
    planning_labels: list[str] | None = Form(default=None),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    import_service = _fatsecret_import_service(request)
    submitted_instructions = (
        cooking_instructions if cooking_instructions is not None else comment
    )
    create_form, pending = _validate_draft_form(
        final_weight_g=final_weight_g,
        cooking_instructions=submitted_instructions,
        food_item_ids=food_item_ids,
        raw_texts=raw_texts,
        masses_g=masses_g,
        ingredient_sources=ingredient_sources,
        fatsecret_candidate_tokens=fatsecret_candidate_tokens,
        import_service=import_service,
    )
    create_form.title = title.strip()
    create_form.category = category
    create_form.tags = tags
    if not create_form.title:
        create_form.errors["title"] = "Enter a recipe name."
        create_form.error_items.insert(0, ("recipe-title-input", "Enter a recipe name."))
    if category not in RECIPE_CATEGORY_OPTIONS:
        create_form.errors["category"] = "Choose a valid recipe category."
        create_form.error_items.append(
            ("recipe-category-input", "Choose a valid recipe category.")
        )
    normalized_tags: list[tuple[str, str]] = []
    normalized_planning_labels: list[str] = []
    try:
        normalized_tags = normalize_recipe_tags(split_tag_input(tags))
        create_form.tags = ", ".join(display_name for _normalized, display_name in normalized_tags)
    except ValueError as exc:
        create_form.errors["tags"] = str(exc)
        create_form.error_items.append(("recipe-details-heading", str(exc)))
    create_form.planning_labels = [
        label for label in RECIPE_PLANNING_LABEL_OPTIONS if label in (planning_labels or [])
    ]
    try:
        normalized_planning_labels = normalize_planning_labels(planning_labels or [])
        create_form.planning_labels = normalized_planning_labels
    except ValueError as exc:
        create_form.errors["planning_labels"] = str(exc)
        create_form.error_items.append(("recipe-planning-labels", str(exc)))
    await _validate_editor_cover(request, user, create_form, cover_token)
    if create_form.errors:
        return await _render_new_recipe_editor(
            request, user, session, draft_form=create_form, status_code=400
        )
    try:
        inputs = await _resolve_recipe_ingredient_rows(
            session, pending, user=user, import_service=import_service
        )
        version = await RecipeService().create_family_with_draft_version(
            session,
            title=create_form.title,
            final_weight_g=Decimal(create_form.final_weight_g),
            ingredients=inputs,
            comment=create_form.cooking_instructions or None,
            created_by=user.id,
            category=category,
            tags=[display_name for _normalized, display_name in normalized_tags],
            planning_labels=normalized_planning_labels,
        )
        version = await RecipeService().confirm_version(session, version.id)
        await _commit_editor_recipe(request, session, user, version, cover_token)
    except (FatSecretCandidateError, IntegrityError, InvalidOperation, ValueError) as exc:
        await session.rollback()
        await session.refresh(user)
        create_form.errors["recipe"] = str(exc) or "The recipe could not be created."
        create_form.error_items.append(("create-recipe-title", create_form.errors["recipe"]))
        return await _render_new_recipe_editor(
            request, user, session, draft_form=create_form, status_code=400
        )
    return _version_redirect(version.id, recipe_saved="created")


@router.post("/recipes/{family_id}/copy")
async def copy_recipe_family(
    family_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    try:
        version = await RecipeService().copy_latest_recipe(
            session, family_id, created_by=user.id
        )
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    await session.commit()
    return _version_redirect(version.id, recipe_saved="copied")


@router.post("/recipes/{family_id}/category")
async def update_recipe_category(
    request: Request,
    family_id: uuid.UUID,
    category: str = Form(...),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    if category not in RECIPE_CATEGORY_OPTIONS:
        raise HTTPException(status_code=400, detail="Invalid recipe category")
    family = await _get_family(session, family_id)
    family.category = category
    family.updated_at = datetime.now(UTC)
    await session.commit()
    if request.headers.get("x-requested-with") == "recipe-category-picker":
        return Response(status_code=204)
    return RedirectResponse("/recipes", status_code=303)


@router.post("/recipes/{family_id}/organization")
async def update_recipe_organization(
    request: Request,
    family_id: uuid.UUID,
    tags: str = Form(default=""),
    planning_labels: list[str] | None = Form(default=None),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    family = await _get_family(session, family_id)
    try:
        organization = await RecipeOrganizationService().replace(
            session,
            family,
            tags=split_tag_input(tags),
            planning_labels=planning_labels or [],
        )
    except ValueError as exc:
        if request.headers.get("x-requested-with") == "recipe-organization":
            return JSONResponse({"detail": str(exc)}, status_code=400)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    posted_version_ids = (
        (
            await session.execute(
                select(TelegramChannelPost.recipe_version_id).where(
                    TelegramChannelPost.recipe_version_id.in_(
                        [version.id for version in family.versions]
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    organization_revision = family.updated_at.isoformat()
    for posted_version_id in posted_version_ids:
        await enqueue_channel_organization_sync(
            session,
            posted_version_id,
            organization_revision=organization_revision,
            requested_by=user.id,
        )
    await session.commit()
    if request.headers.get("x-requested-with") == "recipe-organization":
        return {
            "tags": list(organization.tags),
            "planning_labels": list(organization.planning_labels),
        }
    return RedirectResponse(f"/recipes/{family_id}", status_code=303)


def _pending_cover_payload(token: str, source: str) -> dict[str, str]:
    return {
        "token": token,
        "source": source,
        "preview_url": "/api/recipes/cover/preview?" + urlencode({"token": token}),
    }


@router.post("/api/recipes/cover/upload")
async def prepare_recipe_cover_upload(
    request: Request,
    photo: UploadFile = File(...),
    user: User = Depends(require_role(UserRole.MEMBER)),
):
    try:
        content = await photo.read(MAX_RECIPE_COVER_BYTES + 1)
        token = await _recipe_cover_service(request).prepare_upload(
            user.id, image_bytes=content, declared_mime_type=photo.content_type
        )
    except RecipeCoverImageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await photo.close()
    return _pending_cover_payload(token, "upload")


@router.post("/api/recipes/cover/generate")
async def prepare_recipe_cover_generation(
    request: Request,
    payload: RecipeCoverGenerateRequest,
    user: User = Depends(require_role(UserRole.MEMBER)),
):
    if not request.app.state.settings.gemini_api_key and not hasattr(
        request.app.state, "recipe_cover_image_service"
    ):
        raise HTTPException(status_code=503, detail="Gemini image generation is not configured.")
    if payload.category not in RECIPE_CATEGORY_OPTIONS:
        raise HTTPException(status_code=422, detail="Choose a valid recipe category.")
    try:
        token = await asyncio.wait_for(
            _recipe_cover_service(request).prepare_generated(
                user.id,
                title=payload.title,
                category=payload.category,
                ingredients=[
                    RecipeImageIngredient(item.name, item.mass_g) for item in payload.ingredients
                ],
                cooking_instructions=payload.cooking_instructions,
            ),
            timeout=120,
        )
    except (RecipeCoverImageError, TimeoutError) as exc:
        raise HTTPException(
            status_code=503, detail="The image could not be generated. Please try again."
        ) from exc
    return _pending_cover_payload(token, "gemini")


@router.post("/api/recipes/cover/discard", status_code=204)
async def discard_pending_recipe_cover(
    request: Request,
    payload: RecipeCoverSelectionRequest,
    user: User = Depends(require_role(UserRole.MEMBER)),
):
    await _recipe_cover_service(request).discard_pending(payload.token, user.id)
    return Response(status_code=204)


@router.get("/api/recipes/cover/preview")
async def preview_pending_recipe_cover(
    request: Request,
    token: str = Query(max_length=1000),
    user: User = Depends(require_role(UserRole.MEMBER)),
):
    try:
        content, _source = await _recipe_cover_service(request).pending_image(token, user.id)
    except RecipeCoverImageError as exc:
        raise HTTPException(status_code=404, detail="The image is unavailable or expired.") from exc
    return Response(
        content,
        media_type="image/webp",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


async def _validate_editor_cover(
    request: Request, user: User, state: DraftFormState, token: str
) -> None:
    state.cover_token = token
    if token:
        try:
            await _recipe_cover_service(request).pending_image(token, user.id)
        except RecipeCoverImageError as exc:
            state.cover_token = ""
            state.errors["cover"] = str(exc)
            state.error_items.append(("recipe-editor-image-trigger", str(exc)))


async def _commit_editor_recipe(
    request: Request,
    session: AsyncSession,
    user: User,
    version: RecipeVersion,
    token: str,
    *,
    sync: bool = False,
) -> None:
    service = _recipe_cover_service(request)
    replacement = None
    try:
        if token:
            family = (
                await session.execute(
                    select(RecipeFamily)
                    .where(RecipeFamily.id == version.recipe_family_id)
                    .with_for_update()
                )
            ).scalar_one()
            replacement = await service.apply_pending(family, token, user.id)
            family.updated_at = datetime.now(UTC)
        if sync:
            await queue_session_sync_for_version(session, version.id)
        await session.commit()
    except BaseException:
        await session.rollback()
        if replacement:
            await service.discard(replacement.current_path)
        raise
    if replacement:
        try:
            await service.discard_pending(token, user.id)
            await service.discard(replacement.previous_path)
        except OSError:
            logging.getLogger(__name__).warning(
                "Recipe image saved; superseded image cleanup failed"
            )


@router.get("/recipes/{family_id}/cover")
async def recipe_family_cover(
    request: Request,
    family_id: uuid.UUID,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
):
    del user
    family = await session.get(RecipeFamily, family_id)
    if family is None or not family.cover_image_path:
        raise HTTPException(status_code=404)
    try:
        path = _recipe_cover_service(request).resolve_path(family.cover_image_path)
    except RecipeCoverImageError as exc:
        raise HTTPException(status_code=404) from exc
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(
        path,
        media_type="image/webp",
        headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/recipes/{family_id}/cover/upload")
async def upload_recipe_family_cover(
    request: Request,
    family_id: uuid.UUID,
    cover_image: UploadFile = File(...),
    view: str = "active",
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    del user
    family = await _get_family(session, family_id)
    image_bytes = await cover_image.read(MAX_RECIPE_COVER_BYTES + 1)
    await cover_image.close()
    service = _recipe_cover_service(request)
    try:
        replacement = await service.replace_with_upload(
            family,
            image_bytes=image_bytes,
            declared_mime_type=cover_image.content_type,
        )
    except RecipeCoverImageError:
        await session.rollback()
        return _recipe_cover_redirect(family_id, view=view, error="upload")
    family.updated_at = datetime.now(UTC)
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        await service.discard(replacement.current_path)
        raise
    await service.discard(replacement.previous_path)
    return _recipe_cover_redirect(family_id, view=view, saved="uploaded")


@router.post("/recipes/{family_id}/cover/generate")
async def generate_recipe_family_cover(
    request: Request,
    family_id: uuid.UUID,
    view: str = "active",
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    del user
    if not request.app.state.settings.gemini_api_key and not hasattr(
        request.app.state, "recipe_cover_image_service"
    ):
        return _recipe_cover_redirect(family_id, view=view, error="unavailable")
    family = await _get_family(session, family_id)
    if not family.versions:
        return _recipe_cover_redirect(family_id, view=view, error="generation")
    service = _recipe_cover_service(request)
    try:
        replacement = await service.replace_with_generated(family, family.versions[-1])
    except RecipeCoverImageError:
        await session.rollback()
        return _recipe_cover_redirect(family_id, view=view, error="generation")
    family.updated_at = datetime.now(UTC)
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        await service.discard(replacement.current_path)
        raise
    await service.discard(replacement.previous_path)
    return _recipe_cover_redirect(family_id, view=view, saved="generated")


@router.get("/recipes/{family_id}", response_class=HTMLResponse)
async def recipe_family_detail(
    request: Request,
    family_id: uuid.UUID,
    from_version: uuid.UUID | None = None,
    to_version: uuid.UUID | None = None,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
):
    family = await _get_family(session, family_id)
    comparison = None
    if from_version is not None or to_version is not None:
        if from_version is None or to_version is None:
            raise HTTPException(status_code=400, detail="Choose two recipe versions")
        versions_by_id = {version.id: version for version in family.versions}
        left = versions_by_id.get(from_version)
        right = versions_by_id.get(to_version)
        if left is None or right is None:
            raise HTTPException(status_code=404, detail="Recipe version not found in this family")
        try:
            comparison = RecipeComparisonService().compare(left, right)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    return templates.TemplateResponse(
        request,
        "recipe_detail.html",
        template_context(
            request,
            user,
            family=family,
            comparison=comparison,
            recipe_planning_labels=RECIPE_PLANNING_LABEL_OPTIONS,
        ),
    )


@router.post("/recipes/{family_id}/archive")
async def archive_recipe_family(
    family_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    family = await _get_family(session, family_id)
    family.is_archived = True
    family.updated_at = datetime.now(UTC)
    await session.commit()
    return RedirectResponse("/recipes?view=archived", status_code=303)


@router.post("/recipes/{family_id}/restore")
async def restore_recipe_family(
    family_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    family = await _get_family(session, family_id)
    family.is_archived = False
    family.updated_at = datetime.now(UTC)
    await session.commit()
    return RedirectResponse("/recipes", status_code=303)


@router.post("/recipes/{family_id}/delete")
async def delete_recipe_family(
    request: Request,
    family_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    result = await session.execute(
        select(RecipeFamily)
        .where(RecipeFamily.id == family_id)
        .options(
            selectinload(RecipeFamily.versions).selectinload(RecipeVersion.ingredients),
            selectinload(RecipeFamily.tags),
            selectinload(RecipeFamily.planning_labels),
        )
    )
    family = result.scalar_one_or_none()
    if family is None:
        raise HTTPException(status_code=404)
    cover_image_path = family.cover_image_path
    await session.delete(family)
    await session.commit()
    await _recipe_cover_service(request).discard(cover_image_path)
    return RedirectResponse("/recipes", status_code=303)


@router.post("/recipes/{family_id}/versions/{version_id}/delete")
async def delete_recipe_version(
    request: Request,
    family_id: uuid.UUID,
    version_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    family = await session.get(RecipeFamily, family_id)
    cover_image_path = family.cover_image_path if family is not None else None
    try:
        family_deleted = await RecipeService().delete_version(
            session, version_id, recipe_family_id=family_id
        )
    except LookupError as error:
        raise HTTPException(status_code=404) from error
    await session.commit()
    if family_deleted:
        await _recipe_cover_service(request).discard(cover_image_path)
    destination = "/recipes" if family_deleted else f"/recipes/{family_id}"
    return RedirectResponse(destination, status_code=303)


@router.get("/versions/{version_id}", response_class=HTMLResponse)
async def recipe_version_detail(
    request: Request,
    version_id: uuid.UUID,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
):
    version = await _get_version(session, version_id)
    return await _render_recipe_version_detail(request, user, session, version)


async def _render_recipe_version_detail(
    request: Request,
    user: User,
    session: AsyncSession,
    version: RecipeVersion,
    *,
    draft_form: DraftFormState | None = None,
    status_code: int = 200,
    force_edit: bool = False,
):
    foods = await _food_map_for_version(session, version)
    fatsecret_exports = (
        await session.execute(
            select(FatSecretExport)
            .where(FatSecretExport.recipe_version_id == version.id)
            .order_by(FatSecretExport.content_revision.desc())
        )
    ).scalars().all()
    fatsecret_export = next(
        (
            export
            for export in fatsecret_exports
            if export.content_revision == version.content_revision
        ),
        None,
    )
    telegram_post_query = select(TelegramChannelPost).where(
        TelegramChannelPost.recipe_version_id == version.id
    )
    configured_channel_id = request.app.state.settings.telegram_private_channel_id
    if configured_channel_id:
        telegram_post_query = telegram_post_query.where(
            TelegramChannelPost.channel_id == configured_channel_id
        )
    telegram_post = (
        await session.execute(
            telegram_post_query.order_by(TelegramChannelPost.posted_at.desc()).limit(1)
        )
    ).scalar_one_or_none()
    telegram_outbox = (
        await session.execute(
            select(TelegramOutbox)
            .where(
                TelegramOutbox.dedupe_key
                == f"channel:{version.id}:revision:{version.content_revision}"
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    latest_version_number = (
        await session.execute(
            select(func.max(RecipeVersion.version_number)).where(
                RecipeVersion.recipe_family_id == version.recipe_family_id
            )
        )
    ).scalar_one() or version.version_number
    all_foods, recent_food_ids = await _recipe_editor_foods(session)
    return templates.TemplateResponse(
        request,
        "version_detail.html",
        template_context(
            request,
            user,
            version=version,
            foods=foods,
            all_foods=all_foods,
            all_foods_map={food.id: food for food in all_foods},
            ingredient_editor_recent_food_ids=recent_food_ids,
            recipe_categories=RECIPE_CATEGORY_OPTIONS,
            label_scan_available=bool(request.app.state.settings.gemini_api_key),
            recipe_image_available=(
                bool(request.app.state.settings.gemini_api_key)
                or hasattr(request.app.state, "recipe_cover_image_service")
            ),
            fatsecret_export=fatsecret_export,
            fatsecret_has_history=any(
                export.content_revision < version.content_revision
                for export in fatsecret_exports
            ),
            telegram_post=telegram_post,
            telegram_outbox=telegram_outbox,
            telegram_is_stale=bool(
                telegram_post
                and telegram_post.synced_content_revision < version.content_revision
            ),
            next_version_number=latest_version_number + 1,
            edit_mode=(
                user.role.value in {"admin", "member"}
                and (
                    version.status.value == "draft"
                    or request.query_params.get("edit") == "1"
                    or force_edit
                )
            ),
            instruction_display_html=instruction_source_to_safe_html(version.comment),
            telegram_preview_text=format_recipe_version_message(
                version,
                tags=version.family.tag_names,
                planning_labels=version.family.planning_label_names,
            ),
            draft_form=draft_form,
            recipe_saved=request.query_params.get("recipe_saved"),
        ),
        status_code=status_code,
    )


@router.post("/versions/{version_id}/save")
async def save_recipe_version(
    request: Request,
    version_id: uuid.UUID,
    title: str | None = Form(default=None),
    category: str | None = Form(default=None),
    final_weight_g: str = Form(...),
    cooking_instructions: str | None = Form(default=None),
    food_item_ids: list[str] = Form(...),
    raw_texts: list[str] = Form(...),
    masses_g: list[str] = Form(...),
    ingredient_sources: list[str] | None = Form(default=None),
    fatsecret_candidate_tokens: list[str] | None = Form(default=None),
    save_action: str = Form(default="save_new"),
    cover_token: str = Form(default="", max_length=1000),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    action = save_action.strip().casefold()
    if action not in {"save_draft", "update_current", "save_new"}:
        raise HTTPException(status_code=400, detail="Invalid save action")

    import_service = _fatsecret_import_service(request)
    draft_form, pending_ingredients = _validate_draft_form(
        final_weight_g=final_weight_g,
        cooking_instructions=cooking_instructions,
        food_item_ids=food_item_ids,
        raw_texts=raw_texts,
        masses_g=masses_g,
        ingredient_sources=ingredient_sources,
        fatsecret_candidate_tokens=fatsecret_candidate_tokens,
        import_service=import_service,
    )
    current_metadata = None
    if title is None or category is None:
        current_metadata = await _get_version(session, version_id)
    draft_form.title = (
        title.strip() if title is not None else current_metadata.title
    )
    draft_form.category = (
        category if category is not None else current_metadata.family.category
    )
    if not draft_form.title:
        draft_form.errors["title"] = "Enter a recipe name."
        draft_form.error_items.insert(
            0, ("recipe-title-input", "Enter a recipe name.")
        )
    if draft_form.category not in RECIPE_CATEGORY_OPTIONS:
        draft_form.errors["category"] = "Choose a valid recipe category."
        draft_form.error_items.append(
            ("recipe-category-input", "Choose a valid recipe category.")
        )
    await _validate_editor_cover(request, user, draft_form, cover_token)
    if draft_form.errors:
        version = await _get_version(session, version_id)
        return await _render_recipe_version_detail(
            request,
            user,
            session,
            version,
            draft_form=draft_form,
            status_code=400,
            force_edit=True,
        )

    service = RecipeService()
    try:
        current = await session.get(RecipeVersion, version_id)
        if current is None:
            raise ValueError("Recipe version was not found")
        if action == "save_draft" and current.status != RecipeVersionStatus.DRAFT:
            raise ValueError("Only draft versions can be edited")
        if (
            action == "update_current"
            and current.status != RecipeVersionStatus.CONFIRMED
        ):
            raise ValueError("Only confirmed recipe versions can be updated")
        ingredients = await _resolve_recipe_ingredient_rows(
            session,
            pending_ingredients,
            user=user,
            import_service=import_service,
        )
        if action == "save_draft":
            version = await service.update_draft_version(
                session,
                version_id,
                final_weight_g=Decimal(draft_form.final_weight_g),
                cooking_instructions=draft_form.cooking_instructions or None,
                ingredients=ingredients,
                title=draft_form.title,
                category=draft_form.category,
            )
            saved_state = "draft_updated"
        elif action == "save_new":
            version = await service.save_as_new_version(
                session,
                version_id,
                final_weight_g=Decimal(draft_form.final_weight_g),
                cooking_instructions=draft_form.cooking_instructions or None,
                ingredients=ingredients,
                title=draft_form.title,
                category=draft_form.category,
            )
            saved_state = "new_version"
        else:
            result = await service.update_current_version(
                session,
                version_id,
                final_weight_g=Decimal(draft_form.final_weight_g),
                cooking_instructions=draft_form.cooking_instructions or None,
                ingredients=ingredients,
                title=draft_form.title,
                category=draft_form.category,
            )
            version = result.version
            saved_state = "updated" if result.changed or cover_token else "unchanged"
        await _commit_editor_recipe(request, session, user, version, cover_token, sync=True)
    except ValueError as exc:
        await session.rollback()
        await session.refresh(user)
        draft_form.errors["draft"] = str(exc)
        draft_form.error_items.append(("draft-error", str(exc)))
        version = await _get_version(session, version_id)
        status_code = 409 if "draft" in str(exc).casefold() else 400
        return await _render_recipe_version_detail(
            request,
            user,
            session,
            version,
            draft_form=draft_form,
            status_code=status_code,
            force_edit=True,
        )
    return _version_redirect(version.id, recipe_saved=saved_state)


@router.post("/versions/{version_id}/draft")
async def save_legacy_draft_version(
    request: Request,
    version_id: uuid.UUID,
    final_weight_g: str = Form(...),
    cooking_instructions: str | None = Form(default=None),
    food_item_ids: list[str] = Form(...),
    raw_texts: list[str] = Form(...),
    masses_g: list[str] = Form(...),
    ingredient_sources: list[str] | None = Form(default=None),
    fatsecret_candidate_tokens: list[str] | None = Form(default=None),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    current = await _get_version(session, version_id)
    return await save_recipe_version(
        request=request,
        version_id=version_id,
        title=current.title,
        category=current.family.category,
        final_weight_g=final_weight_g,
        cooking_instructions=cooking_instructions,
        food_item_ids=food_item_ids,
        raw_texts=raw_texts,
        masses_g=masses_g,
        ingredient_sources=ingredient_sources,
        fatsecret_candidate_tokens=fatsecret_candidate_tokens,
        save_action="save_draft",
        cover_token="",
        user=user,
        session=session,
    )


@router.post("/versions/{version_id}/duplicate")
async def duplicate_version(
    version_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    version = await RecipeService().duplicate_as_draft(session, version_id)
    await session.commit()
    return RedirectResponse(f"/versions/{version.id}", status_code=303)


@router.post("/versions/{version_id}/calculate")
async def calculate_version(
    version_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    version = await RecipeService().recalculate_version(session, version_id)
    await session.commit()
    return RedirectResponse(f"/versions/{version.id}", status_code=303)


@router.post("/versions/{version_id}/confirm")
async def confirm_version(
    version_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    version = await RecipeService().confirm_version(session, version_id)
    await queue_session_sync_for_version(session, version.id)
    await session.commit()
    return RedirectResponse(f"/versions/{version.id}", status_code=303)


@router.post("/versions/{version_id}/post-to-telegram")
async def post_version_to_telegram(
    request: Request,
    version_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    try:
        if not request.app.state.settings.telegram_private_channel_id:
            raise TelegramChannelNotConfigured("Channel is not configured")
        event = await enqueue_channel_publish(session, version_id, requested_by=user.id)
        if event.status == TelegramJobStatus.FAILED:
            event.status = TelegramJobStatus.PENDING
            event.attempts = 0
            event.next_attempt_at = None
            event.last_error = None
    except (TelegramChannelNotConfigured, LookupError, ValueError) as exc:
        await session.rollback()
        return _version_redirect(version_id, telegram_sync_error=str(exc))
    await session.commit()
    sync_state = "succeeded" if event.status == TelegramJobStatus.SUCCEEDED else "queued"
    return _version_redirect(version_id, telegram_sync=sync_state)


@router.post("/versions/{version_id}/export-fatsecret")
async def export_version_to_fatsecret(
    request: Request,
    version_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    exporter = getattr(request.app.state, "fatsecret_exporter", None)
    if exporter is None:
        exporter = FatSecretExporter(settings=request.app.state.settings)
    try:
        result = await exporter.export_version(session, version_id, requested_by=user.id)
    except (FatSecretClientError, ValueError) as exc:
        await session.rollback()
        return _version_redirect(version_id, fatsecret_sync_error=str(exc))
    await session.commit()
    return _version_redirect(
        version_id,
        fatsecret_sync=(
            "current" if result is not None and result.already_exported else "exported"
        ),
    )


@router.post("/versions/{version_id}/fatsecret-diary")
async def add_version_to_fatsecret_diary(
    request: Request,
    version_id: uuid.UUID,
    meal: str = Form(...),
    user: User = Depends(require_role(UserRole.MEMBER)),
    session: AsyncSession = Depends(get_session),
):
    if user.telegram_user_id is None:
        return _version_redirect(
            version_id,
            fatsecret_diary_error="FatSecret diary needs a Telegram-linked web user.",
        )

    service = getattr(request.app.state, "fatsecret_diary_service", None)
    if service is None:
        service = FatSecretDiaryService(settings=request.app.state.settings)
    try:
        result = await service.add_version_to_diary(
            session,
            version_id,
            telegram_user_id=user.telegram_user_id,
            meal=meal,
        )
    except (FatSecretClientError, ValueError) as exc:
        await session.rollback()
        return _version_redirect(version_id, fatsecret_diary_error=str(exc))

    await session.commit()
    return _version_redirect(version_id, fatsecret_diary="added", meal=result.meal)


@router.get("/admin/users", response_class=HTMLResponse)
async def users_admin(
    request: Request,
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    users = (await session.execute(select(User).order_by(User.display_name))).scalars().all()
    return templates.TemplateResponse(
        request,
        "admin_users.html",
        template_context(request, user, users=users, roles=[role.value for role in UserRole]),
    )


@router.post("/admin/users/{user_id}")
async def update_user(
    request: Request,
    user_id: uuid.UUID,
    role: str = Form(...),
    is_active: bool = Form(default=False),
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404)
    new_role = UserRole(role)
    removing_active_admin = (
        target.is_active
        and target.role == UserRole.ADMIN
        and (not is_active or new_role != UserRole.ADMIN)
    )
    if removing_active_admin:
        remaining_admins = (
            await session.execute(
                select(func.count(User.id)).where(
                    User.id != target.id,
                    User.role == UserRole.ADMIN,
                    User.is_active.is_(True),
                )
            )
        ).scalar_one()
        if remaining_admins == 0:
            raise HTTPException(
                status_code=409,
                detail="At least one active administrator must remain.",
            )
    target.role = new_role
    target.is_active = is_active
    if not is_active:
        await auth_service_from_request(request).revoke_user_sessions(session, target.id)
    await session.commit()
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/admin/users/{user_id}/revoke-sessions")
async def revoke_user_sessions(
    request: Request,
    user_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    target = await session.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404)
    await auth_service_from_request(request).revoke_user_sessions(session, target.id)
    await session.commit()
    return RedirectResponse("/admin/users", status_code=303)


async def _job_counts(session: AsyncSession, model) -> dict[str, int]:
    rows = await session.execute(select(model.status, func.count(model.id)).group_by(model.status))
    return {status.value: count for status, count in rows}


@router.get("/admin/integrations", response_class=HTMLResponse)
async def integrations_admin(
    request: Request,
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    settings = request.app.state.settings
    heartbeat = await session.get(AppSetting, "telegram_worker_heartbeat")
    diagnostic = await session.get(AppSetting, "telegram_diagnostic")
    failed_outbox_jobs = (
        await session.execute(
            select(TelegramOutbox)
            .where(TelegramOutbox.status == TelegramJobStatus.FAILED)
            .order_by(TelegramOutbox.updated_at.desc())
            .limit(20)
        )
    ).scalars().all()
    failed_inbox_jobs = (
        await session.execute(
            select(TelegramUpdateInbox)
            .where(TelegramUpdateInbox.status == TelegramJobStatus.FAILED)
            .order_by(TelegramUpdateInbox.updated_at.desc())
            .limit(20)
        )
    ).scalars().all()
    app_url = urlparse(settings.app_base_url)
    app_url_warning = None
    if app_url.scheme not in {"http", "https"} or not app_url.netloc:
        app_url_warning = "APP_BASE_URL is not a valid web URL."
    elif app_url.hostname in {"127.0.0.1", "localhost", "::1"}:
        app_url_warning = "Loopback links will not open the NAS from another device."
    elif settings.telegram_update_mode.casefold() == "webhook" and app_url.scheme != "https":
        app_url_warning = "Webhook production mode requires a public HTTPS APP_BASE_URL."
    return templates.TemplateResponse(
        request,
        "admin_integrations.html",
        template_context(
            request,
            user,
            settings=settings,
            app_url_warning=app_url_warning,
            inbox_counts=await _job_counts(session, TelegramUpdateInbox),
            outbox_counts=await _job_counts(session, TelegramOutbox),
            heartbeat=heartbeat.value if heartbeat else None,
            diagnostic=diagnostic.value if diagnostic else None,
            failed_outbox=[
                {
                    "id": job.id,
                    "event_type": job.event_type.value,
                    "last_error": _redact_known_secrets(settings, job.last_error),
                    "attempts": job.attempts,
                }
                for job in failed_outbox_jobs
            ],
            failed_inbox=[
                {
                    "id": job.id,
                    "update_id": job.update_id,
                    "last_error": _redact_known_secrets(settings, job.last_error),
                    "attempts": job.attempts,
                }
                for job in failed_inbox_jobs
            ],
        ),
    )


@router.get("/admin/export/household.json")
async def export_household_data(
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    del user
    generated_at = datetime.now(UTC)
    payload = await HouseholdExportService().build(session, generated_at=generated_at)
    content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    return Response(
        content=content.encode("utf-8"),
        media_type="application/json",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{household_export_filename(generated_at)}"'
            ),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/admin/food-reviews", response_class=HTMLResponse)
async def food_reviews_admin(
    request: Request,
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    runs = (
        await session.execute(
            select(FoodReviewRun).order_by(FoodReviewRun.created_at.desc()).limit(24)
        )
    ).scalars().all()
    return templates.TemplateResponse(
        request,
        "admin_food_reviews.html",
        template_context(request, user, runs=runs),
    )


@router.post("/admin/food-reviews/run")
async def run_food_review_admin(
    request: Request,
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    del user
    period_key = datetime.now(ZoneInfo(request.app.state.settings.app_timezone)).strftime("%Y-%m")
    try:
        run = await FoodReviewService(request.app.state.settings).run_period(session, period_key)
        await session.commit()
    except IntegrityError:
        await session.rollback()
        run = (
            await session.execute(
                select(FoodReviewRun).where(FoodReviewRun.period_key == period_key)
            )
        ).scalar_one_or_none()
        if run is None:
            raise HTTPException(
                status_code=503, detail="The monthly food review could not be started"
            ) from None
    return RedirectResponse(f"/admin/food-reviews/{run.id}", status_code=303)


@router.post("/admin/food-reviews/{run_id}/retry")
async def retry_food_review_admin(
    request: Request,
    run_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    del user
    existing = await session.get(FoodReviewRun, run_id)
    if existing is None:
        raise HTTPException(status_code=404)
    run = await FoodReviewService(request.app.state.settings).run_period(
        session, existing.period_key, retry_failed=True
    )
    await session.commit()
    return RedirectResponse(f"/admin/food-reviews/{run.id}", status_code=303)


@router.get("/admin/food-reviews/{run_id}", response_class=HTMLResponse)
async def food_review_detail_admin(
    request: Request,
    run_id: uuid.UUID,
    confirm: uuid.UUID | None = None,
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    run = await session.get(FoodReviewRun, run_id)
    if run is None:
        raise HTTPException(status_code=404)
    proposals = (
        await session.execute(
            select(FoodReviewProposal)
            .where(FoodReviewProposal.run_id == run.id)
            .order_by(FoodReviewProposal.created_at, FoodReviewProposal.id)
        )
    ).scalars().all()
    conversations = (
        await session.execute(
            select(FoodReviewConversation).where(
                FoodReviewConversation.proposal_id.in_([item.id for item in proposals])
            )
        )
    ).scalars().all() if proposals else []
    messages = (
        await session.execute(
            select(FoodReviewMessage)
            .where(
                FoodReviewMessage.conversation_id.in_([item.id for item in conversations])
            )
            .order_by(FoodReviewMessage.created_at)
        )
    ).scalars().all() if conversations else []
    conversation_proposals = {
        conversation.id: conversation.proposal_id for conversation in conversations
    }
    discussion_by_proposal: dict[uuid.UUID, list[FoodReviewMessage]] = {}
    for message in messages:
        proposal_id = conversation_proposals[message.conversation_id]
        discussion_by_proposal.setdefault(proposal_id, []).append(message)
    proposal_food_ids = {
        uuid.UUID(food_id)
        for proposal in proposals
        for food_id in proposal.source_food_ids
    }
    proposal_food_ids.update(
        proposal.suggested_target_id
        for proposal in proposals
        if proposal.suggested_target_id is not None
    )
    proposal_foods = (
        await session.execute(select(FoodItem).where(FoodItem.id.in_(proposal_food_ids)))
    ).scalars().all() if proposal_food_ids else []
    proposal_food_map = {str(food.id): food for food in proposal_foods}
    return templates.TemplateResponse(
        request,
        "admin_food_review_detail.html",
        template_context(
            request,
            user,
            run=run,
            proposals=proposals,
            confirm_proposal_id=confirm,
            candidate_groups=(run.deterministic_payload or {}).get("candidate_groups", []),
            discussion_by_proposal=discussion_by_proposal,
            proposal_food_map=proposal_food_map,
            notice=request.query_params.get("notice"),
            error=request.query_params.get("error"),
        ),
    )


@router.post("/admin/food-reviews/proposals/{proposal_id}/approve")
async def approve_food_review_proposal(
    request: Request,
    proposal_id: uuid.UUID,
    revision: int = Form(...),
    confirmed: bool = Form(default=False),
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    proposal = await session.get(FoodReviewProposal, proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404)
    proposal_anchor = f"proposal-{proposal.id}"
    if not confirmed:
        return RedirectResponse(
            f"/admin/food-reviews/{proposal.run_id}?confirm={proposal.id}#{proposal_anchor}",
            status_code=303,
        )
    try:
        await FoodReviewService(request.app.state.settings).execute_proposal(
            session,
            proposal.id,
            expected_revision=revision,
            actor=user,
        )
        await session.commit()
        params = {"notice": "Proposal executed"}
    except (ValueError, LookupError, PermissionError, IntegrityError) as exc:
        await session.rollback()
        failed = await session.get(FoodReviewProposal, proposal_id)
        if failed is not None and failed.status == FoodReviewProposalStatus.PENDING:
            failed.status = FoodReviewProposalStatus.FAILED
            failed.error_message = str(exc)[:2000]
            await session.commit()
        params = {"error": str(exc)}
    return RedirectResponse(
        f"/admin/food-reviews/{proposal.run_id}?{urlencode(params)}#{proposal_anchor}",
        status_code=303,
    )


@router.post("/admin/food-reviews/proposals/{proposal_id}/reject")
async def reject_food_review_proposal(
    request: Request,
    proposal_id: uuid.UUID,
    revision: int = Form(...),
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    proposal = await session.get(FoodReviewProposal, proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404)
    proposal_anchor = f"proposal-{proposal.id}"
    try:
        await FoodReviewService(request.app.state.settings).reject_proposal(
            session,
            proposal.id,
            expected_revision=revision,
            actor=user,
        )
        await session.commit()
        params = {"notice": "Proposal rejected"}
    except (ValueError, LookupError, PermissionError) as exc:
        await session.rollback()
        params = {"error": str(exc)}
    return RedirectResponse(
        f"/admin/food-reviews/{proposal.run_id}?{urlencode(params)}#{proposal_anchor}",
        status_code=303,
    )


@router.post("/admin/integrations/test-telegram")
async def test_telegram_integration(
    request: Request,
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    del user
    settings = request.app.state.settings
    result: dict = {"ok": False, "checked_at": datetime.now(UTC).isoformat()}
    if not settings.telegram_bot_token:
        result["error"] = "Telegram bot token is not configured."
    else:
        from aiogram import Bot

        bot = Bot(settings.telegram_bot_token)
        try:
            identity = await bot.get_me()
            webhook = await bot.get_webhook_info()
            result.update(
                {
                    "ok": True,
                    "bot": f"@{identity.username}" if identity.username else identity.full_name,
                    "webhook_url": webhook.url or None,
                    "pending_updates": webhook.pending_update_count,
                    "last_error": webhook.last_error_message,
                }
            )
            if settings.telegram_private_channel_id:
                chat = await bot.get_chat(settings.telegram_private_channel_id)
                result["channel"] = chat.title or str(chat.id)
                membership = await bot.get_chat_member(chat.id, identity.id)
                result["channel_membership"] = membership.status
                result["can_post_messages"] = getattr(
                    membership, "can_post_messages", membership.status == "creator"
                )
        except Exception as exc:
            result["error"] = _redact_known_secrets(settings, str(exc))[:500]
        finally:
            await bot.session.close()
    stored = await session.get(AppSetting, "telegram_diagnostic")
    if stored is None:
        session.add(AppSetting(key="telegram_diagnostic", value=result))
    else:
        stored.value = result
    await session.commit()
    return RedirectResponse("/admin/integrations", status_code=303)


@router.post("/admin/integrations/outbox/{job_id}/retry")
async def retry_telegram_outbox(
    job_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    del user
    job = await session.get(TelegramOutbox, job_id)
    if job is None:
        raise HTTPException(status_code=404)
    job.status = TelegramJobStatus.PENDING
    job.attempts = 0
    job.next_attempt_at = None
    job.locked_at = None
    job.last_error = None
    await session.commit()
    return RedirectResponse("/admin/integrations", status_code=303)


@router.post("/admin/integrations/inbox/{job_id}/retry")
async def retry_telegram_inbox(
    job_id: uuid.UUID,
    user: User = Depends(require_role(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_session),
):
    del user
    job = await session.get(TelegramUpdateInbox, job_id)
    if job is None:
        raise HTTPException(status_code=404)
    job.status = TelegramJobStatus.PENDING
    job.attempts = 0
    job.next_attempt_at = None
    job.locked_at = None
    job.last_error = None
    await session.commit()
    return RedirectResponse("/admin/integrations", status_code=303)


def _parse_recipe_ingredient_rows(
    food_item_ids: list[str],
    raw_texts: list[str],
    masses_g: list[str],
    *,
    ingredient_sources: list[str] | None,
    fatsecret_candidate_tokens: list[str] | None,
    import_service: FatSecretFoodImportService,
) -> list[PendingRecipeIngredient]:
    ingredients: list[PendingRecipeIngredient] = []
    sources = _aligned_values(ingredient_sources, len(food_item_ids), "local")
    tokens = _aligned_values(fatsecret_candidate_tokens, len(food_item_ids), "")
    for food_item_id, raw_text, mass_g, source, token in zip(
        food_item_ids, raw_texts, masses_g, sources, tokens, strict=False
    ):
        food_item_id = food_item_id.strip() if food_item_id else ""
        raw_text = raw_text.strip() if raw_text else ""
        mass_g = mass_g.strip() if mass_g else ""
        source = source.strip().casefold() if source else "local"
        token = token.strip() if token else ""
        if not food_item_id and not token and not raw_text and not mass_g:
            continue
        if not mass_g:
            raise HTTPException(status_code=400, detail="Food and grams are required")
        try:
            parsed_mass_g = Decimal(mass_g)
            if parsed_mass_g <= 0:
                raise InvalidOperation
        except (ValueError, InvalidOperation) as exc:
            raise HTTPException(status_code=400, detail="Invalid ingredient row") from exc
        parsed_food_id: uuid.UUID | None = None
        candidate: FatSecretFoodCandidate | None = None
        if source == "fatsecret":
            try:
                candidate = import_service.unsign(token)
            except FatSecretCandidateError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        else:
            try:
                parsed_food_id = uuid.UUID(food_item_id)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid ingredient row") from exc
        ingredients.append(
            PendingRecipeIngredient(
                food_item_id=parsed_food_id,
                raw_text=raw_text or "ingredient",
                mass_g=parsed_mass_g,
                fatsecret_candidate=candidate,
            )
        )
    if not ingredients:
        raise HTTPException(status_code=400, detail="At least one ingredient is required")
    return ingredients


def _validate_draft_form(
    *,
    final_weight_g: str,
    cooking_instructions: str | None,
    food_item_ids: list[str],
    raw_texts: list[str],
    masses_g: list[str],
    ingredient_sources: list[str] | None,
    fatsecret_candidate_tokens: list[str] | None,
    import_service: FatSecretFoodImportService,
) -> tuple[DraftFormState, list[PendingRecipeIngredient]]:
    rows: list[DraftIngredientRow] = []
    errors: dict[str, str] = {}
    error_items: list[tuple[str, str]] = []
    ingredients: list[PendingRecipeIngredient] = []
    normalized_weight = final_weight_g.strip()
    normalized_instructions = cooking_instructions.strip() if cooking_instructions else ""

    def add_error(key: str, target: str, message: str) -> None:
        errors[key] = message
        error_items.append((target, message))

    try:
        parsed_weight = Decimal(normalized_weight)
        if parsed_weight <= 0:
            raise InvalidOperation
    except (InvalidOperation, ValueError):
        add_error(
            "final_weight_g",
            "final-weight-g",
            "Enter a final cooked weight greater than 0 g.",
        )

    sources = _aligned_values(ingredient_sources, len(food_item_ids), "local")
    tokens = _aligned_values(fatsecret_candidate_tokens, len(food_item_ids), "")
    for index, values in enumerate(
        zip(food_item_ids, raw_texts, masses_g, sources, tokens, strict=False), start=1
    ):
        food_item_id, raw_text, mass_g, ingredient_source, candidate_token = values
        normalized_food_id = food_item_id.strip() if food_item_id else ""
        normalized_raw_text = raw_text.strip() if raw_text else ""
        normalized_mass = mass_g.strip() if mass_g else ""
        normalized_source = ingredient_source.strip().casefold() if ingredient_source else "local"
        normalized_token = candidate_token.strip() if candidate_token else ""
        parsed_food_id: uuid.UUID | None = None
        candidate: FatSecretFoodCandidate | None = None
        if normalized_source == "fatsecret":
            try:
                candidate = import_service.unsign(normalized_token)
            except FatSecretCandidateError as exc:
                add_error(
                    f"ingredient_{index}_food",
                    f"ingredient-{index}-food",
                    str(exc),
                )
        elif normalized_food_id:
            try:
                parsed_food_id = uuid.UUID(normalized_food_id)
            except ValueError:
                add_error(
                    f"ingredient_{index}_food",
                    f"ingredient-{index}-food",
                    f"Choose a food for ingredient {index} from the local list.",
                )

        rows.append(
            DraftIngredientRow(
                food_item_id=parsed_food_id,
                raw_text=normalized_raw_text,
                mass_g=normalized_mass,
                ingredient_source=normalized_source,
                fatsecret_candidate_token=normalized_token,
                fatsecret_candidate=candidate,
            )
        )
        if (
            not normalized_food_id
            and not normalized_token
            and not normalized_raw_text
            and not normalized_mass
        ):
            continue
        if (
            parsed_food_id is None
            and candidate is None
            and f"ingredient_{index}_food" not in errors
        ):
            add_error(
                f"ingredient_{index}_food",
                f"ingredient-{index}-food",
                f"Choose a food for ingredient {index} from the local list.",
            )
        if not normalized_mass:
            add_error(
                f"ingredient_{index}_mass",
                f"ingredient-{index}-mass",
                f"Enter grams greater than 0 for ingredient {index}.",
            )
            continue
        try:
            parsed_mass = Decimal(normalized_mass)
            if parsed_mass <= 0:
                raise InvalidOperation
        except (InvalidOperation, ValueError):
            add_error(
                f"ingredient_{index}_mass",
                f"ingredient-{index}-mass",
                f"Enter grams greater than 0 for ingredient {index}.",
            )
            continue
        if parsed_food_id is not None or candidate is not None:
            ingredients.append(
                PendingRecipeIngredient(
                    food_item_id=parsed_food_id,
                    raw_text=normalized_raw_text or "ingredient",
                    mass_g=parsed_mass,
                    fatsecret_candidate=candidate,
                )
            )

    if not ingredients and not any(key.startswith("ingredient_") for key in errors):
        add_error(
            "ingredients",
            "ingredients-heading",
            "At least one ingredient is required.",
        )

    return (
        DraftFormState(
            final_weight_g=normalized_weight,
            cooking_instructions=normalized_instructions,
            ingredients=rows,
            errors=errors,
            error_items=error_items,
        ),
        ingredients,
    )


def _aligned_values(values: list[str] | None, length: int, default: str) -> list[str]:
    aligned = list(values or [])[:length]
    aligned.extend([default] * (length - len(aligned)))
    return aligned


async def _resolve_recipe_ingredient_rows(
    session: AsyncSession,
    rows: list[PendingRecipeIngredient],
    *,
    user: User,
    import_service: FatSecretFoodImportService,
) -> list[RecipeIngredientInput]:
    resolved: list[RecipeIngredientInput] = []
    for row in rows:
        food_item_id = row.food_item_id
        raw_text = row.raw_text
        if row.fatsecret_candidate is not None:
            food = await import_service.resolve_food(
                session,
                row.fatsecret_candidate,
                created_by=user.id,
            )
            food_item_id = food.id
            raw_text = row.fatsecret_candidate.canonical_name
        if food_item_id is None:
            raise ValueError("Ingredient food could not be resolved")
        resolved.append(
            RecipeIngredientInput(
                food_item_id=food_item_id,
                raw_text=raw_text,
                mass_g=row.mass_g,
            )
        )
    return resolved


async def _get_food(session: AsyncSession, food_id: uuid.UUID) -> FoodItem:
    result = await session.execute(
        select(FoodItem).where(FoodItem.id == food_id).options(selectinload(FoodItem.aliases))
    )
    food = result.scalar_one_or_none()
    if food is None:
        raise HTTPException(status_code=404)
    return food


async def _get_family(session: AsyncSession, family_id: uuid.UUID) -> RecipeFamily:
    result = await session.execute(
        select(RecipeFamily)
        .where(RecipeFamily.id == family_id)
        .options(
            selectinload(RecipeFamily.versions).selectinload(RecipeVersion.ingredients),
            selectinload(RecipeFamily.tags),
            selectinload(RecipeFamily.planning_labels),
        )
    )
    family = result.scalar_one_or_none()
    if family is None:
        raise HTTPException(status_code=404)
    return family


async def _get_version(session: AsyncSession, version_id: uuid.UUID) -> RecipeVersion:
    result = await session.execute(
        select(RecipeVersion)
        .where(RecipeVersion.id == version_id)
        .options(
            selectinload(RecipeVersion.ingredients).selectinload(RecipeIngredient.food_item),
            selectinload(RecipeVersion.family).selectinload(RecipeFamily.tags),
            selectinload(RecipeVersion.family).selectinload(RecipeFamily.planning_labels),
        )
    )
    version = result.scalar_one_or_none()
    if version is None:
        raise HTTPException(status_code=404)
    return version


async def _food_map_for_version(
    session: AsyncSession, version: RecipeVersion
) -> dict[uuid.UUID, FoodItem]:
    ids = [ingredient.food_item_id for ingredient in version.ingredients if ingredient.food_item_id]
    if not ids:
        return {}
    foods = (await session.execute(select(FoodItem).where(FoodItem.id.in_(ids)))).scalars().all()
    return {food.id: food for food in foods}
