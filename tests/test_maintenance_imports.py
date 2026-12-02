"""Housekeeping must not load Telegram delivery or image-processing runtimes."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("module", ["app.maintenance", "app.services.food_review"])
def test_housekeeping_imports_stay_independent_of_delivery(module, tmp_path):
    code = f"""
import importlib
import json
import sys
importlib.import_module({module!r})
print(json.dumps({{
    'telegram_worker': 'app.services.telegram_jobs' in sys.modules,
    'aiogram': 'aiogram' in sys.modules,
    'images': 'PIL' in sys.modules,
}}))
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=tmp_path,
        env={
            "PATH": os.defpath,
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "APP_ENV": "local",
        },
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    assert json.loads(result.stdout) == {
        "telegram_worker": False,
        "aiogram": False,
        "images": False,
    }
