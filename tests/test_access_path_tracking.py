"""Exercise file/console records, including hostile paths, through real ASGI requests."""
import json

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles

from app.web.access_logs import WebsiteAccessMiddleware


@pytest.mark.parametrize(('url', 'safe_path'), [
    ('/.env?token=private-query', '/.env'),
    ('/.git/config', '/.git/config'),
    ('/wp-admin/private-path-value', '/wp-admin/[redacted]'),
    ('/private-token-value', '/[redacted]'),
    ('/reset/123456', '/[redacted]/[redacted]'),
    ('/wp-admin/alice%40example.com', '/wp-admin/[redacted]'),
    ('/wp-admin/token=private-token', '/wp-admin/[redacted]'),
    ('/wp-admin/%0Aprivate-log-line', '/wp-admin/[redacted]'),
    ('/wp-admin/' + 'a' * 1000, '/wp-admin/[redacted]'),
])
async def test_unmatched_paths_are_useful_bounded_and_private(tmp_path, caplog, url, safe_path):
    path = tmp_path / 'access.jsonl'
    app = WebsiteAccessMiddleware(Starlette(), log_path=str(path))
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver') as c:
        assert (await c.get(url, headers={'cookie': 'private-cookie'})).status_code == 404
    event = json.loads(path.read_text())
    assert event['request_kind'] == 'unmatched'
    assert event['path'] == safe_path
    assert len(event['path']) <= 256
    assert event['route'] == 'unmatched'
    console = [json.loads(r.getMessage()) for r in caplog.records if r.name == 'app.access']
    assert console == [event]
    assert 'private-' not in path.read_text()


async def test_static_file_success_and_miss_are_identifiable_without_leaking_names(tmp_path):
    assets = tmp_path / 'assets'
    assets.mkdir()
    (assets / 'app-build123.js').write_text('/* public code */')
    path = tmp_path / 'access.jsonl'
    app = WebsiteAccessMiddleware(Starlette(routes=[
        Mount('/static', app=StaticFiles(directory=assets)),
    ]), log_path=str(path))
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver') as c:
        assert (await c.get('/static/app-build123.js?token=private-token')).status_code == 200
        assert (await c.get('/static/private-file.js')).status_code == 404
        assert (await c.get('/static/../private-token')).status_code == 404
    events = [json.loads(line) for line in path.read_text().splitlines()]
    assert events[0]['request_kind'] == 'static'
    assert events[0]['route'] == '/static/{path}'
    assert events[0]['path'] == '/static/app-build123.js'
    assert events[1]['request_kind'] == 'static'
    assert events[1]['path'] == '/static/[redacted]'
    assert events[2]['request_kind'] == 'unmatched'
    assert 'private-' not in path.read_text()


async def test_unmatched_path_depth_is_bounded(tmp_path):
    path = tmp_path / 'access.jsonl'
    app = WebsiteAccessMiddleware(Starlette(), log_path=str(path))
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://testserver') as c:
        await c.get('/' + '/'.join(['wp-admin'] * 500))
    event = json.loads(path.read_text())
    assert len(event['path']) <= 256
    assert event['path'].endswith('/[truncated]')
