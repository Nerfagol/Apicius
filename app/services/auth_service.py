from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import unquote

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models.users import User, UserRole, WebLoginCode, WebSession
from app.observability import timed


class AuthError(ValueError):
    pass


class LoginNotAllowed(AuthError):
    pass


class LoginCodeExpired(AuthError):
    pass


class LoginCodeInvalid(AuthError):
    pass


@dataclass(frozen=True)
class AuthSettings:
    secret_key: str
    admin_ids: set[int]
    allowed_ids: set[int]
    code_ttl_seconds: int = 600
    session_ttl_days: int = 90

    @classmethod
    def from_settings(cls, settings: Settings) -> AuthSettings:
        return cls(
            secret_key=settings.secret_key,
            admin_ids=settings.admin_telegram_user_ids,
            allowed_ids=settings.allowed_telegram_user_ids,
            code_ttl_seconds=settings.login_code_ttl_seconds,
            session_ttl_days=settings.web_session_ttl_days,
        )


@dataclass(frozen=True)
class LoginGrant:
    code: str
    link_token: str
    expires_at: datetime
    return_path: str


def role_allows(actual: UserRole, required: UserRole) -> bool:
    order = {
        UserRole.READONLY: 0,
        UserRole.MEMBER: 1,
        UserRole.ADMIN: 2,
    }
    return order[actual] >= order[required]


def _as_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class AuthService:
    def __init__(self, settings: AuthSettings) -> None:
        self.settings = settings

    def _hash_code(self, code: str) -> str:
        return hashlib.sha256(f"{self.settings.secret_key}:{code}".encode()).hexdigest()

    def _hash_session_token(self, token: str) -> str:
        return hashlib.sha256(f"{self.settings.secret_key}:session:{token}".encode()).hexdigest()

    def csrf_token(self, session_token: str) -> str:
        return hmac.new(
            self.settings.secret_key.encode(),
            f"csrf:{session_token}".encode(),
            hashlib.sha256,
        ).hexdigest()

    def csrf_token_is_valid(self, session_token: str, provided_token: str | None) -> bool:
        if not provided_token:
            return False
        return hmac.compare_digest(self.csrf_token(session_token), provided_token)

    @staticmethod
    def validate_return_path(value: str | None) -> str:
        path = (value or "/").strip()
        decoded = unquote(path)
        if (
            not path.startswith("/")
            or path.startswith("//")
            or decoded.startswith("//")
            or "\\" in decoded
            or "://" in path
            or any(segment == ".." for segment in decoded.split("/"))
            or any(ord(character) < 32 for character in decoded)
        ):
            return "/"
        return path

    def _is_allowed(self, telegram_user_id: int) -> bool:
        return telegram_user_id in self.settings.allowed_ids

    def _role_for(self, telegram_user_id: int) -> UserRole:
        if telegram_user_id in self.settings.admin_ids:
            return UserRole.ADMIN
        return UserRole.MEMBER

    async def create_login_code(
        self,
        session: AsyncSession,
        *,
        telegram_user_id: int,
        username: str | None,
        display_name: str,
        now: datetime | None = None,
        return_path: str = "/",
    ) -> str:
        grant = await self.create_login_grant(
            session,
            telegram_user_id=telegram_user_id,
            username=username,
            display_name=display_name,
            now=now,
            return_path=return_path,
        )
        return grant.code

    @timed("auth.login_grant")
    async def create_login_grant(
        self,
        session: AsyncSession,
        *,
        telegram_user_id: int,
        username: str | None,
        display_name: str,
        now: datetime | None = None,
        return_path: str = "/",
    ) -> LoginGrant:
        if not self._is_allowed(telegram_user_id):
            raise LoginNotAllowed("Telegram user is not in the allowlist")
        existing_user = (
            await session.execute(
                select(User).where(User.telegram_user_id == telegram_user_id)
            )
        ).scalar_one_or_none()
        if existing_user is not None and not existing_user.is_active:
            raise LoginNotAllowed("This user account is inactive")

        current_time = now or datetime.now(UTC)
        code = f"{secrets.randbelow(1_000_000):06d}"
        link_token = secrets.token_urlsafe(32)
        expires_at = current_time + timedelta(seconds=self.settings.code_ttl_seconds)
        safe_return_path = self.validate_return_path(return_path)
        login_code = WebLoginCode(
            telegram_user_id=telegram_user_id,
            username=username,
            display_name=display_name,
            code_hash=self._hash_code(code),
            link_token_hash=self._hash_code(link_token),
            return_path=safe_return_path,
            expires_at=expires_at,
        )
        session.add(login_code)
        await session.flush()
        return LoginGrant(
            code=code,
            link_token=link_token,
            expires_at=expires_at,
            return_path=safe_return_path,
        )

    async def consume_login_code(
        self,
        session: AsyncSession,
        *,
        code: str,
        now: datetime | None = None,
    ) -> User:
        return await self._consume_login_grant(
            session,
            WebLoginCode.code_hash == self._hash_code(code.strip()),
            now=now,
        )

    async def consume_magic_link(
        self,
        session: AsyncSession,
        *,
        token: str,
        now: datetime | None = None,
    ) -> tuple[User, str]:
        result = await session.execute(
            select(WebLoginCode).where(
                WebLoginCode.link_token_hash == self._hash_code(token.strip())
            )
        )
        login_code = result.scalar_one_or_none()
        user = await self._consume_login_grant(session, login_code=login_code, now=now)
        return user, self.validate_return_path(login_code.return_path if login_code else "/")

    async def _consume_login_grant(
        self,
        session: AsyncSession,
        criterion=None,
        *,
        login_code: WebLoginCode | None = None,
        now: datetime | None = None,
    ) -> User:
        current_time = now or datetime.now(UTC)
        if login_code is None:
            result = await session.execute(select(WebLoginCode).where(criterion))
            login_code = result.scalar_one_or_none()
        if login_code is None or login_code.consumed_at is not None:
            raise LoginCodeExpired("Login code is invalid or already used")
        if _as_aware_utc(login_code.expires_at) < _as_aware_utc(current_time):
            raise LoginCodeExpired("Login code has expired")
        if not self._is_allowed(login_code.telegram_user_id):
            raise LoginNotAllowed("Telegram user is no longer allowed")

        consumed = await session.execute(
            update(WebLoginCode)
            .where(
                WebLoginCode.id == login_code.id,
                WebLoginCode.consumed_at.is_(None),
                WebLoginCode.expires_at >= current_time,
            )
            .values(consumed_at=current_time)
            .returning(WebLoginCode.id)
            .execution_options(synchronize_session="fetch")
        )
        if consumed.scalar_one_or_none() is None:
            raise LoginCodeExpired("Login code is invalid or already used")
        result = await session.execute(
            select(User).where(User.telegram_user_id == login_code.telegram_user_id)
        )
        user = result.scalar_one_or_none()
        if user is None:
            user = User(
                telegram_user_id=login_code.telegram_user_id,
                username=login_code.username,
                display_name=login_code.display_name,
                role=self._role_for(login_code.telegram_user_id),
                is_active=True,
            )
            session.add(user)
        else:
            if not user.is_active:
                raise LoginNotAllowed("This user account is inactive")
            user.username = login_code.username
            user.display_name = login_code.display_name
        await session.flush()
        return user

    async def create_web_session(
        self,
        session: AsyncSession,
        *,
        user_id: uuid.UUID,
        user_agent: str | None = None,
        now: datetime | None = None,
    ) -> str:
        current_time = now or datetime.now(UTC)
        token = secrets.token_urlsafe(32)
        session.add(
            WebSession(
                user_id=user_id,
                token_hash=self._hash_session_token(token),
                user_agent=(user_agent or "")[:512] or None,
                last_seen_at=current_time,
                expires_at=current_time + timedelta(days=self.settings.session_ttl_days),
            )
        )
        await session.flush()
        return token

    async def load_web_session(
        self,
        session: AsyncSession,
        token: str,
        *,
        now: datetime | None = None,
    ) -> tuple[User, WebSession] | None:
        current_time = now or datetime.now(UTC)
        result = await session.execute(
            select(WebSession, User)
            .join(User, User.id == WebSession.user_id)
            .where(WebSession.token_hash == self._hash_session_token(token))
        )
        row = result.one_or_none()
        if row is None:
            return None
        web_session, user = row
        if (
            web_session.revoked_at is not None
            or _as_aware_utc(web_session.expires_at) <= _as_aware_utc(current_time)
            or not user.is_active
        ):
            return None
        if _as_aware_utc(web_session.last_seen_at) <= current_time - timedelta(days=1):
            web_session.last_seen_at = current_time
            await session.flush()
        return user, web_session

    async def revoke_web_session(
        self, session: AsyncSession, token: str, *, now: datetime | None = None
    ) -> None:
        await session.execute(
            update(WebSession)
            .where(
                WebSession.token_hash == self._hash_session_token(token),
                WebSession.revoked_at.is_(None),
            )
            .values(revoked_at=now or datetime.now(UTC))
        )

    async def revoke_user_sessions(
        self, session: AsyncSession, user_id: uuid.UUID, *, now: datetime | None = None
    ) -> None:
        await session.execute(
            update(WebSession)
            .where(WebSession.user_id == user_id, WebSession.revoked_at.is_(None))
            .values(revoked_at=now or datetime.now(UTC))
        )
