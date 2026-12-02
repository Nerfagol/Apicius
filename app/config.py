from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from ipaddress import ip_network
from typing import Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _parse_id_set(raw: str | None) -> set[int]:
    if not raw:
        return set()
    return {int(part.strip()) for part in raw.split(",") if part.strip()}


@dataclass(frozen=True)
class FatSecretUserAuth:
    auth_token: str
    auth_secret: str


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
        populate_by_name=True,
    )

    frontend_engine: Literal["jinja", "react"] = "jinja"
    app_env: str = "local"
    app_base_url: str = "http://localhost:8088"
    app_allowed_hosts_raw: str | None = Field(default=None, alias="APP_ALLOWED_HOSTS")
    app_timezone: str = "Europe/London"
    secret_key: str = "change-me"
    database_url: str = "postgresql+psycopg://kbju:kbju_change_me@localhost:5438/kbju"
    log_level: str = "INFO"
    web_access_log_path: str | None = None
    upload_dir: str = "data/uploads"
    trust_proxy_headers: bool = False
    forwarded_allow_ips: str = "127.0.0.1"
    login_rate_limit_attempts: int = Field(default=5, ge=1, le=100)
    login_rate_limit_window_seconds: int = Field(default=900, ge=60, le=86_400)
    auth_cleanup_retention_days: int = Field(default=30, ge=1, le=365)
    telegram_job_retention_days: int = Field(default=30, ge=1, le=365)
    backup_retention_days: int = Field(default=30, ge=1, le=365)
    backup_interval_seconds: int = Field(default=86_400, ge=300)

    telegram_bot_token: str | None = None
    telegram_private_channel_id: str | None = None
    telegram_update_mode: str = "polling"
    telegram_webhook_url: str | None = None
    telegram_webhook_secret: str | None = None
    telegram_bot_username: str | None = None
    telegram_session_ttl_hours: int = 72
    telegram_inbox_concurrency: int = Field(default=4, ge=1, le=8)
    admin_telegram_user_ids_raw: str | None = Field(default=None, alias="ADMIN_TELEGRAM_USER_IDS")
    allowed_telegram_user_ids_raw: str | None = Field(
        default=None, alias="ALLOWED_TELEGRAM_USER_IDS"
    )
    login_code_ttl_seconds: int = 600
    web_session_ttl_days: int = 90

    gemini_api_key: str | None = None
    gemini_model_text: str = "gemini-2.5-flash-lite"
    gemini_model_vision: str = "gemini-2.5-flash"
    gemini_model_image: str = "gemini-3.1-flash-image"
    gemini_model_food_review: str | None = None
    gemini_recipe_timeout_seconds: float = Field(default=30, gt=0, le=120)
    gemini_ranking_timeout_seconds: float = Field(default=5, gt=0, le=120)
    gemini_translation_timeout_seconds: float = Field(default=10, gt=0, le=120)
    gemini_classification_timeout_seconds: float = Field(default=5, gt=0, le=120)
    gemini_label_timeout_seconds: float = Field(default=45, gt=0, le=120)
    food_review_enabled: bool = True
    food_review_day: int = Field(default=1, ge=1, le=28)
    food_review_hour: int = Field(default=9, ge=0, le=23)
    food_review_check_interval_seconds: int = Field(default=3600, ge=60)
    food_review_discussion_ttl_minutes: int = Field(default=30, ge=1)

    enable_open_food_facts_search: bool = True
    enable_usda_search: bool = True
    usda_api_key: str | None = None
    open_food_facts_user_agent: str = "FamilyKBJUBot/0.1"
    external_food_search_limit: int = 5

    fatsecret_consumer_key: str | None = None
    fatsecret_consumer_secret: str | None = None
    fatsecret_profile_user_id: str = "family_kbju"
    fatsecret_profile_auth_token: str | None = None
    fatsecret_profile_auth_secret: str | None = None
    fatsecret_user_auths_json: str | None = None
    fatsecret_client_id: str | None = None
    fatsecret_client_secret: str | None = None
    fatsecret_access_mode: str = "premier_free_us"
    fatsecret_region: str = "US"
    fatsecret_language: str = "en"
    fatsecret_brand_name: str = "Family Kitchen"
    fatsecret_brand_type: str = "manufacturer"
    enable_fatsecret_uk_dataset: bool = False
    enable_fatsecret_barcode_lookup: bool = False
    enable_fatsecret_autocomplete: bool = True
    enable_fatsecret_food_categories: bool = False
    enable_fatsecret_create_custom_food: bool = True

    @property
    def admin_telegram_user_ids(self) -> set[int]:
        return _parse_id_set(self.admin_telegram_user_ids_raw)

    @property
    def allowed_telegram_user_ids(self) -> set[int]:
        return _parse_id_set(self.allowed_telegram_user_ids_raw) | self.admin_telegram_user_ids

    @property
    def app_allowed_hosts(self) -> list[str]:
        if not self.app_allowed_hosts_raw:
            return []
        hosts = {
            host.strip().casefold()
            for host in self.app_allowed_hosts_raw.split(",")
            if host.strip()
        }
        hosts.update({"localhost", "127.0.0.1"})
        return sorted(hosts)

    @property
    def fatsecret_user_auths(self) -> dict[int, FatSecretUserAuth]:
        if not self.fatsecret_user_auths_json:
            return {}
        raw = json.loads(self.fatsecret_user_auths_json)
        auths: dict[int, FatSecretUserAuth] = {}
        for telegram_user_id, values in raw.items():
            token = values.get("auth_token") if isinstance(values, dict) else None
            secret = values.get("auth_secret") if isinstance(values, dict) else None
            if not token or not secret:
                raise ValueError(
                    "FATSECRET_USER_AUTHS_JSON entries must include auth_token and auth_secret"
                )
            auths[int(telegram_user_id)] = FatSecretUserAuth(
                auth_token=str(token), auth_secret=str(secret)
            )
        return auths

    @model_validator(mode="after")
    def validate_runtime_configuration(self) -> Settings:
        try:
            ZoneInfo(self.app_timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"APP_TIMEZONE is not valid: {self.app_timezone}") from exc

        mode = self.telegram_update_mode.strip().casefold()
        if mode not in {"polling", "webhook"}:
            raise ValueError("TELEGRAM_UPDATE_MODE must be 'polling' or 'webhook'")

        if self.app_env.strip().casefold() != "production":
            return self

        errors: list[str] = []
        proxy_peers = [part.strip() for part in self.forwarded_allow_ips.split(",")]
        try:
            if not proxy_peers or any(not peer for peer in proxy_peers):
                raise ValueError
            for peer in proxy_peers:
                ip_network(peer, strict=False)
        except ValueError:
            errors.append(
                "FORWARDED_ALLOW_IPS must contain explicit IP addresses or CIDR networks, "
                "never a wildcard"
            )
        app_url = urlparse(self.app_base_url)
        if app_url.scheme != "https" or not app_url.hostname:
            errors.append("APP_BASE_URL must be an absolute HTTPS URL")
        if len(self.secret_key) < 32 or self.secret_key == "change-me":
            errors.append("SECRET_KEY must be a non-default value of at least 32 characters")
        if not self.app_allowed_hosts:
            errors.append("APP_ALLOWED_HOSTS must contain the deployment hostname")
        elif app_url.hostname and app_url.hostname.casefold() not in self.app_allowed_hosts:
            errors.append("APP_ALLOWED_HOSTS must include the APP_BASE_URL hostname")
        database_url = urlparse(self.database_url)
        if (
            not database_url.scheme.startswith("postgresql")
            or not database_url.hostname
            or not database_url.username
            or not database_url.password
            or len(database_url.password) < 16
            or "kbju_change_me" in self.database_url
            or "change-me" in self.database_url
            or "replace-with-a-random-password" in self.database_url
        ):
            errors.append(
                "DATABASE_URL must use PostgreSQL with a non-default password of at least "
                "16 characters"
            )
        if not self.telegram_bot_token:
            errors.append("TELEGRAM_BOT_TOKEN is required")
        if not self.allowed_telegram_user_ids:
            errors.append("ALLOWED_TELEGRAM_USER_IDS or ADMIN_TELEGRAM_USER_IDS is required")
        if mode == "webhook":
            webhook_url = urlparse(self.telegram_webhook_url or "")
            if webhook_url.scheme != "https" or not webhook_url.hostname:
                errors.append("TELEGRAM_WEBHOOK_URL must be an absolute HTTPS URL")
            elif app_url.hostname and webhook_url.hostname != app_url.hostname:
                errors.append("TELEGRAM_WEBHOOK_URL must use the APP_BASE_URL hostname")
            if not self.telegram_webhook_secret or len(self.telegram_webhook_secret) < 32:
                errors.append("TELEGRAM_WEBHOOK_SECRET must contain at least 32 characters")
        if not self.telegram_bot_username:
            errors.append("TELEGRAM_BOT_USERNAME is required")
        if not self.trust_proxy_headers:
            errors.append("TRUST_PROXY_HEADERS must be true behind a trusted reverse proxy")
        if errors:
            raise ValueError("Invalid production configuration: " + "; ".join(errors))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
