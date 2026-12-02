# Contributing

Use Python 3.12 or 3.13, Node.js 22.12 or newer and the matching npm CLI.
Use a disposable PostgreSQL database for persistence tests. Keep provider
credentials and real household data out of all test fixtures and issue reports.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -c requirements-production.txt -e '.[dev]'
python -m playwright install chromium
npm --prefix frontend ci --ignore-scripts
npm --prefix frontend run build
npm --prefix frontend test
python -m ruff check .
python -m pytest
```

For PostgreSQL-specific tests, set `KBJU_TEST_POSTGRES_URL` to a disposable
`postgresql+psycopg://` database named `kbju_ai_test`.
The tests recreate tables there. Never point it at a live database.

Send small pull requests with a clear behavior change and focused tests.
Include an Alembic migration for schema changes and update the config example
and deployment guide when setup changes. Keep grams as the weight unit and
require user review before importing external foods.

Browser workflow tests run against synthetic records. The legacy pixel
comparisons use local screenshot references if present. Set
`UPDATE_RECIPE_UI_SCREENSHOTS=1` when intentionally generating a reviewed local
reference set.
