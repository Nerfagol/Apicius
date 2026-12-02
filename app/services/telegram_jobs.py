from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from aiogram import Bot, Dispatcher
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Update
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.models.food_reviews import FoodReviewProposal, FoodReviewRun
from app.models.integrations import AppSetting
from app.models.recipes import RecipeIngredient, RecipeVersion, RecipeVersionStatus
from app.models.telegram import (
    TelegramJobStatus,
    TelegramOutbox,
    TelegramOutboxEventType,
    TelegramRecipeSession,
    TelegramRecipeSessionState,
    TelegramUpdateInbox,
)
from app.models.users import User
from app.observability import timed_stage
from app.services.auth_service import AuthService, AuthSettings
from app.services.recipe_service import RecipeService
from app.services.telegram_outbox import (
    enqueue_channel_organization_sync as enqueue_channel_organization_sync,
)
from app.services.telegram_outbox import (
    enqueue_channel_publish as enqueue_channel_publish,
)
from app.services.telegram_outbox import (
    enqueue_telegram_event as enqueue_telegram_event,
)
from app.services.telegram_outbox import (
    queue_session_sync as queue_session_sync,
)
from app.services.telegram_outbox import (
    queue_session_sync_for_version as queue_session_sync_for_version,
)
from app.services.telegram_publisher import TelegramPublisher
from app.services.telegram_recipe_photos import TelegramRecipePhotoService, attach_channel_photo
from app.services.telegram_recipe_workflow import (
    VERSION_EDITOR_WARNING,
    TelegramRecipeWorkflow,
)
from app.services.telegram_ui import (
    EMOJI_CANCEL,
    EMOJI_CONFIRM,
    EMOJI_EDIT,
    EMOJI_POST,
    EMOJI_SEARCH,
    EMOJI_WEB,
    build_fatsecret_meal_rows,
    button_label,
)
from app.services.telegram_version_editor_ui import (
    build_version_editor_keyboard,
    format_version_editor_text,
)
from app.services.telegram_workspace import (
    fit_workspace_html,
    format_recipe_workspace,
    skipped_synonyms_from_warnings,
    workspace_prompt,
)

RETRY_DELAYS = (5, 30, 120, 600, 3600)
TERMINAL_SESSION_STATES = {
    TelegramRecipeSessionState.CONFIRMED,
    TelegramRecipeSessionState.CANCELLED,
    TelegramRecipeSessionState.ERROR,
    TelegramRecipeSessionState.SUPERSEDED,
    TelegramRecipeSessionState.EXPIRED,
}


def _queue_wait_ms(job) -> int:
    created = getattr(job, "created_at", None)
    if created is None:
        return 0
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return max(0, round((datetime.now(UTC) - created).total_seconds() * 1000))


class BotSender:
    def __init__(self, bot: Bot) -> None:
        self.bot = bot

    async def send_message(
        self, *, chat_id, text=None, rich_message=None,
        reply_markup=None, parse_mode=None, photo=None
    ):
        if rich_message is not None:
            return await self.bot.send_rich_message(
                chat_id=chat_id, rich_message=attach_channel_photo(rich_message, photo),
                reply_markup=reply_markup,
            )
        return await self.bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )

    async def edit_message(
        self, *, chat_id, message_id, text=None, rich_message=None,
        reply_markup=None, parse_mode=None, photo=None
    ):
        if rich_message is not None:
            return await self.bot.edit_message_text(
                chat_id=chat_id, message_id=int(message_id),
                rich_message=attach_channel_photo(rich_message, photo), reply_markup=reply_markup,
            )
        return await self.bot.edit_message_text(
            chat_id=chat_id,
            message_id=int(message_id),
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )


class TelegramJobWorker:
    def __init__(
        self,
        *,
        settings: Settings,
        bot: Bot,
        dispatcher: Dispatcher,
        session_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.settings = settings
        self.bot = bot
        self.dispatcher = dispatcher
        self.session_factory = session_factory
        self.sender = BotSender(bot)
        self._next_heartbeat_at = 0.0
        self._next_expiry_scan_at = 0.0

    async def run(self, *, process_inbox: bool, stop_event=None, lease=None) -> None:
        from app.services.telegram_worker_runtime import TelegramWorkerRuntime

        await TelegramWorkerRuntime(self, lease=lease).run(
            process_inbox=process_inbox, stop_event=stop_event or asyncio.Event()
        )

    async def process_inbox_once(self) -> bool:
        job = await self._claim(TelegramUpdateInbox)
        if job is None:
            return False
        await self.process_inbox_job(job)
        return True

    async def process_inbox_job(self, job) -> None:
        with timed_stage("telegram.inbox", new_trace=True,
                         queue_wait_ms=_queue_wait_ms(job),
                         attempt=job.attempts + 1) as event:
            try:
                update = Update.model_validate(job.payload, context={"bot": self.bot})
                await self.dispatcher.feed_update(self.bot, update, durable_worker=True)
            except Exception as exc:
                event["outcome"] = "error"
                await self._fail(TelegramUpdateInbox, job.id, exc)
            else:
                await self._succeed(TelegramUpdateInbox, job.id)

    async def process_outbox_once(self) -> bool:
        job = await self._claim(TelegramOutbox)
        if job is None:
            return False
        await self.process_outbox_job(job)
        return True

    async def process_outbox_job(self, job) -> None:
        with timed_stage("telegram.outbox", new_trace=True,
                         queue_wait_ms=_queue_wait_ms(job),
                         attempt=job.attempts + 1) as event:
            try:
                if job.event_type == TelegramOutboxEventType.SESSION_MESSAGE_SYNC:
                    await self._sync_session_message(uuid.UUID(job.payload["session_id"]))
                elif job.event_type == TelegramOutboxEventType.CHANNEL_VERSION_PUBLISH:
                    requested_by = job.payload.get("requested_by")
                    if job.payload.get("generate_cover") is True:
                        await TelegramRecipePhotoService(self.settings).ensure_cover(
                            self.session_factory, uuid.UUID(job.payload["version_id"])
                        )
                    async with self.session_factory() as session:
                        await TelegramPublisher(
                            settings=self.settings, sender=self.sender
                        ).post_version(
                            session,
                            uuid.UUID(job.payload["version_id"]),
                            requested_by=uuid.UUID(requested_by) if requested_by else None,
                        )
                        await session.commit()
                elif job.event_type == TelegramOutboxEventType.FOOD_REVIEW_READY:
                    await self._send_food_review_ready(
                        uuid.UUID(job.payload["run_id"]),
                        uuid.UUID(job.payload["user_id"]),
                        int(job.payload["telegram_user_id"]),
                    )
                else:
                    raise ValueError(f"Unknown Telegram outbox event: {job.event_type}")
            except Exception as exc:
                event["outcome"] = "error"
                await self._fail(TelegramOutbox, job.id, exc)
            else:
                await self._succeed(TelegramOutbox, job.id)

    async def _send_food_review_ready(
        self,
        run_id: uuid.UUID,
        user_id: uuid.UUID,
        telegram_user_id: int,
    ) -> None:
        async with self.session_factory() as session:
            run = await session.get(FoodReviewRun, run_id)
            user = await session.get(User, user_id)
            if run is None or user is None or not user.is_active or user.role.value != "admin":
                return
            proposals = (
                await session.execute(
                    select(FoodReviewProposal).where(FoodReviewProposal.run_id == run.id)
                )
            ).scalars().all()
            counts: dict[str, int] = {}
            for proposal in proposals:
                counts[proposal.kind.value] = counts.get(proposal.kind.value, 0) + 1
            count_text = "\n".join(
                f"• {kind.replace('_', ' ')}: {count}"
                for kind, count in sorted(counts.items())
            ) or "No changes were proposed."
            return_path = f"/admin/food-reviews/{run.id}"
            grant = await AuthService(
                AuthSettings.from_settings(self.settings)
            ).create_login_grant(
                session,
                telegram_user_id=telegram_user_id,
                username=user.username,
                display_name=user.display_name,
                return_path=return_path,
            )
            web_url = (
                f"{self.settings.app_base_url.rstrip('/')}/auth/telegram?"
                f"{urlencode({'token': grant.link_token})}"
            )
            markup = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="Review in Telegram",
                            callback_data=f"foodreview:open:{run.id}",
                        ),
                        InlineKeyboardButton(text="Open in Web", url=web_url),
                    ]
                ]
            )
            await self.sender.send_message(
                chat_id=telegram_user_id,
                text=(
                    f"Monthly food review for {run.period_key} is ready.\n\n"
                    f"{count_text}\n\n"
                    "Gemini is advisory only; every catalog change still requires confirmation."
                ),
                reply_markup=markup,
            )
            await session.commit()

    async def _sync_session_message(self, session_id: uuid.UUID) -> None:
        async with self.session_factory() as session:
            recipe_session = await session.get(TelegramRecipeSession, session_id)
            if recipe_session is None:
                return
            if recipe_session.draft_recipe_version_id is None:
                text = workspace_prompt(
                    "Recipe updated",
                    "The ingredient was updated in the web app. Use /resume to continue.",
                )
                sent = None
                if recipe_session.active_message_id is not None:
                    try:
                        await self.sender.edit_message(
                            chat_id=recipe_session.chat_id,
                            message_id=recipe_session.active_message_id,
                            text=text,
                            reply_markup=None,
                            parse_mode="HTML",
                        )
                    except Exception:
                        sent = await self.sender.send_message(
                            chat_id=recipe_session.chat_id,
                            text=text,
                            reply_markup=None,
                            parse_mode="HTML",
                        )
                else:
                    sent = await self.sender.send_message(
                        chat_id=recipe_session.chat_id,
                        text=text,
                        reply_markup=None,
                        parse_mode="HTML",
                    )
                if sent is not None:
                    recipe_session.active_message_id = sent.message_id
                await session.commit()
                return
            version = (
                await session.execute(
                    select(RecipeVersion)
                    .where(RecipeVersion.id == recipe_session.draft_recipe_version_id)
                    .options(
                        selectinload(RecipeVersion.ingredients).selectinload(
                            RecipeIngredient.food_item
                        )
                    )
                )
            ).scalar_one_or_none()
            if version is None:
                return
            confirmed = version.status == RecipeVersionStatus.CONFIRMED
            warnings = (recipe_session.parsed_json or {}).get("warnings", [])
            is_version_editor = bool(
                not confirmed
                and version.parent_version_id is not None
                and VERSION_EDITOR_WARNING in warnings
            )
            editor_result = None
            if is_version_editor:
                editor_result = (
                    await TelegramRecipeWorkflow(
                        self.settings
                    ).refresh_version_editor_session(session, recipe_session.id)
                )
                version = editor_result.version
                assert version is not None
                text = (
                    "ℹ️ Draft updated in the web app.\n\n"
                    + format_version_editor_text(editor_result)
                )
                return_path = f"/versions/{version.id}?edit=1"
            else:
                text = (
                    "ℹ️ Updated in the web app.\n\n"
                    + format_recipe_workspace(
                        version,
                        confirmed=confirmed,
                        detailed=False,
                        skipped_synonyms=skipped_synonyms_from_warnings(warnings),
                    )
                )
                return_path = f"/versions/{version.id}"
            web_url = (
                f"{self.settings.app_base_url.rstrip('/')}/login?"
                f"{urlencode({'next': return_path})}"
            )
            user = (
                await session.execute(
                    select(User).where(
                        User.telegram_user_id == recipe_session.telegram_user_id
                    )
                )
            ).scalar_one_or_none()
            if (
                user is not None
                and recipe_session.telegram_user_id
                in self.settings.allowed_telegram_user_ids
            ):
                grant = await AuthService(
                    AuthSettings.from_settings(self.settings)
                ).create_login_grant(
                    session,
                    telegram_user_id=recipe_session.telegram_user_id,
                    username=user.username,
                    display_name=user.display_name,
                    return_path=return_path,
                )
                web_url = (
                    f"{self.settings.app_base_url.rstrip('/')}/auth/telegram?"
                    f"{urlencode({'token': grant.link_token})}"
                )
            text = fit_workspace_html(text)
            if editor_result is not None:
                markup = build_version_editor_keyboard(
                    editor_result, web_url=lambda _path: web_url
                )
            else:
                markup = self._version_markup(
                    version.id,
                    session_id=recipe_session.id,
                    confirmed=confirmed,
                    web_url=web_url,
                )
            sent = None
            if recipe_session.active_message_id is not None:
                try:
                    await self.sender.edit_message(
                        chat_id=recipe_session.chat_id,
                        message_id=recipe_session.active_message_id,
                        text=text,
                        reply_markup=markup,
                        parse_mode="HTML",
                    )
                except Exception:
                    sent = await self.sender.send_message(
                        chat_id=recipe_session.chat_id,
                        text=text,
                        reply_markup=markup,
                        parse_mode="HTML",
                    )
            else:
                sent = await self.sender.send_message(
                    chat_id=recipe_session.chat_id,
                    text=text,
                    reply_markup=markup,
                    parse_mode="HTML",
                )
            if sent is not None:
                recipe_session.active_message_id = sent.message_id
            await session.commit()

    def _version_markup(
        self,
        version_id: uuid.UUID,
        *,
        session_id: uuid.UUID,
        confirmed: bool,
        web_url: str,
    ) -> InlineKeyboardMarkup:
        if confirmed:
            rows = [
                [
                    InlineKeyboardButton(
                        text=button_label("Post to channel", EMOJI_POST),
                        callback_data=f"recipe:post:{version_id}",
                    )
                ],
                *build_fatsecret_meal_rows(version_id),
                [
                    InlineKeyboardButton(
                        text=button_label("Review details", EMOJI_SEARCH),
                        callback_data=f"recipe:view:details:{session_id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=button_label("Open in Web", EMOJI_WEB), url=web_url
                    )
                ],
            ]
        else:
            rows = [
                [
                    InlineKeyboardButton(
                        text=button_label("Confirm recipe", EMOJI_CONFIRM),
                        callback_data=f"recipe:confirm:{session_id}",
                    ),
                    InlineKeyboardButton(
                        text=button_label("Review details", EMOJI_SEARCH),
                        callback_data=f"recipe:view:details:{session_id}",
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text=button_label("Edit ingredients", EMOJI_EDIT),
                        callback_data=f"recipe:view:ingredients:{session_id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=button_label("Open in Web", EMOJI_WEB), url=web_url
                    ),
                    InlineKeyboardButton(
                        text=button_label("Cancel", EMOJI_CANCEL),
                        callback_data=f"recipe:cancel:{session_id}",
                    ),
                ],
            ]
        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def _claim(self, model):
        now = datetime.now(UTC)
        stale = now - timedelta(minutes=10)
        async with self.session_factory() as session:
            job = (
                await session.execute(
                    select(model)
                    .where(
                        or_(
                            model.status == TelegramJobStatus.PENDING,
                            model.status == TelegramJobStatus.FAILED,
                            (
                                (model.status == TelegramJobStatus.PROCESSING)
                                & (model.locked_at < stale)
                            ),
                        ),
                        model.attempts < len(RETRY_DELAYS),
                        or_(model.next_attempt_at.is_(None), model.next_attempt_at <= now),
                    )
                    .order_by(model.created_at)
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if job is None:
                return None
            job.status = TelegramJobStatus.PROCESSING
            job.locked_at = now
            await session.commit()
            return job

    async def _succeed(self, model, job_id: uuid.UUID) -> None:
        async with self.session_factory() as session:
            job = await session.get(model, job_id)
            if job is not None:
                job.status = TelegramJobStatus.SUCCEEDED
                job.processed_at = datetime.now(UTC)
                job.locked_at = None
                job.last_error = None
                await session.commit()

    async def _fail(self, model, job_id: uuid.UUID, exc: Exception) -> None:
        async with self.session_factory() as session:
            job = await session.get(model, job_id)
            if job is None:
                return
            job.attempts += 1
            error = str(exc)
            for secret in (
                self.settings.telegram_bot_token,
                self.settings.telegram_webhook_secret,
            ):
                if secret:
                    error = error.replace(secret, "[redacted]")
            job.last_error = error[:2000]
            job.locked_at = None
            if job.attempts >= len(RETRY_DELAYS):
                job.status = TelegramJobStatus.FAILED
                job.next_attempt_at = None
            else:
                job.status = TelegramJobStatus.PENDING
                job.next_attempt_at = datetime.now(UTC) + timedelta(
                    seconds=RETRY_DELAYS[job.attempts - 1]
                )
            await session.commit()

    async def expire_sessions(self, *, excluded_user_ids=()) -> None:
        cutoff = datetime.now(UTC) - timedelta(hours=self.settings.telegram_session_ttl_hours)
        async with self.session_factory() as session:
            sessions = (
                await session.execute(
                    select(TelegramRecipeSession).where(
                        TelegramRecipeSession.state.not_in(TERMINAL_SESSION_STATES),
                        TelegramRecipeSession.updated_at < cutoff,
                        TelegramRecipeSession.telegram_user_id.not_in(excluded_user_ids),
                    )
                )
            ).scalars()
            changed = False
            for recipe_session in sessions:
                if recipe_session.draft_recipe_version_id is not None:
                    version = await session.get(
                        RecipeVersion, recipe_session.draft_recipe_version_id
                    )
                    if (
                        version is not None
                        and version.parent_version_id is not None
                        and version.status == RecipeVersionStatus.DRAFT
                    ):
                        version_id = version.id
                        family_id = version.recipe_family_id
                        recipe_session.draft_recipe_version_id = None
                        await session.flush()
                        await RecipeService().delete_version(
                            session,
                            version_id,
                            recipe_family_id=family_id,
                        )
                recipe_session.state = TelegramRecipeSessionState.EXPIRED
                recipe_session.cancellation_reason = "expired"
                changed = True
            if changed:
                await session.commit()

    async def record_heartbeat(self) -> None:
        async with self.session_factory() as session:
            heartbeat = await session.get(AppSetting, "telegram_worker_heartbeat")
            value = {
                "at": datetime.now(UTC).isoformat(),
                "mode": self.settings.telegram_update_mode,
            }
            if heartbeat is None:
                session.add(AppSetting(key="telegram_worker_heartbeat", value=value))
            else:
                heartbeat.value = value
            await session.commit()
