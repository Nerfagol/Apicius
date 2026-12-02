"""The website must enqueue Telegram work without loading its delivery runtime."""

import json
import os
import subprocess
import sys
from pathlib import Path


def test_web_application_imports_do_not_load_telegram_delivery(tmp_path):
    root = Path(__file__).resolve().parents[1]
    web = tmp_path / "app/web"
    web.mkdir(parents=True)
    for name in ("static", "templates"):
        (web / name).symlink_to(root / "app/web" / name, target_is_directory=True)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import json
import sys
import app.main
import asyncio
from httpx import ASGITransport, AsyncClient
async def health():
    from sqlalchemy import func, select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.config import Settings
    from app.db import Base
    from app.models.foods import FoodItem, FoodSource, FoodState
    from app.models.telegram import TelegramOutbox
    from app.models.users import User, UserRole
    from app.services.auth_service import AuthService, AuthSettings
    config = Settings(
        _env_file=None, app_env='local', secret_key='synthetic', gemini_api_key=None,
        telegram_private_channel_id='@synthetic', telegram_bot_token='123:synthetic',
    )
    engine = create_async_engine('sqlite+aiosqlite:///:memory:')
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    auth = AuthService(AuthSettings(secret_key='synthetic', admin_ids=set(), allowed_ids={42}))
    async with factory() as session:
        user = User(telegram_user_id=42, display_name='Test', role=UserRole.MEMBER, is_active=True)
        food = FoodItem(
            canonical_name='Rice', state=FoodState.RAW, source=FoodSource.MANUAL,
            kcal_per_100g=100, protein_per_100g=2, fat_per_100g=1, carbs_per_100g=22,
        )
        session.add_all([user, food])
        await session.flush()
        token = await auth.create_web_session(session, user_id=user.id)
        food_id = str(food.id)
        await session.commit()
    application = app.main.create_app(config, factory)
    transport = ASGITransport(app=application)
    async with AsyncClient(
        transport=transport, base_url='http://test', cookies={'kbju_session': token},
        headers={'Accept': 'application/vnd.kbju.page+json'},
    ) as client:
        status = (await client.get('/health')).status_code
        for path in ('/recipes', '/foods', '/recipes/new'):
            assert (await client.get(path)).status_code == 200
        saved = await client.post('/recipes', data={
            'title':'Rice dish', 'category':'Sides', 'final_weight_g':'100',
            'food_item_ids':food_id, 'raw_texts':'Rice', 'masses_g':'100',
        })
        assert saved.status_code == 200
        detail = await client.get(saved.json()['redirect'])
        version_id = detail.json()['data']['version']['id']
        assert (await client.post(f'/versions/{version_id}/confirm')).status_code == 200
        queued = await client.post(f'/versions/{version_id}/post-to-telegram')
        assert queued.status_code == 200
        assert 'telegram_sync=queued' in queued.json()['redirect']
    async with factory() as session:
        assert await session.scalar(select(func.count(TelegramOutbox.id))) >= 1
    await engine.dispose()
    return status
status = asyncio.run(health())
print(json.dumps({
    'worker': 'app.services.telegram_jobs' in sys.modules,
    'inbox_middleware': 'app.services.telegram_inbox' in sys.modules,
    'publisher': 'app.services.telegram_publisher' in sys.modules,
    'bot': 'app.bot.main' in sys.modules,
    'aiogram': 'aiogram' in sys.modules,
    'health': status,
}))
""",
        ],
        cwd=tmp_path,
        env={"PATH": os.defpath, "PYTHONPATH": str(root), "APP_ENV": "local"},
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    data = json.loads(result.stdout)
    assert data.pop("health") == 200
    assert data == {
        "worker": False,
        "inbox_middleware": False,
        "publisher": False,
        "bot": False,
        "aiogram": False,
    }


def test_legacy_telegram_interfaces_keep_identical_objects():
    from app.services import telegram_inbox, telegram_ingress, telegram_jobs, telegram_outbox
    from app.services.telegram_publisher import TelegramChannelNotConfigured

    for name in (
        "enqueue_telegram_event",
        "enqueue_channel_publish",
        "enqueue_channel_organization_sync",
        "queue_session_sync",
        "queue_session_sync_for_version",
    ):
        assert getattr(telegram_jobs, name) is getattr(telegram_outbox, name)
    assert telegram_inbox.enqueue_telegram_update is telegram_ingress.enqueue_telegram_update
    assert TelegramChannelNotConfigured is telegram_outbox.TelegramChannelNotConfigured
