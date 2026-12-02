from __future__ import annotations

import argparse
import asyncio
import json
import selectors
import sys
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.db import AsyncSessionFactory
from app.services.external_foods import UsdaFoodDataProvider
from app.services.food_catalog_import import (
    FoodCatalogImportError,
    FoodCatalogImportService,
    load_food_catalog_manifest,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate, preview, or apply a reviewed food catalog manifest."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate = subparsers.add_parser(
        "validate",
        help="Validate the manifest and search USDA for pending generic candidates.",
    )
    validate.add_argument("manifest", type=Path)
    validate.add_argument("--output", type=Path, required=True)

    preview = subparsers.add_parser(
        "preview",
        help="Build a read-only database-aware import plan.",
    )
    preview.add_argument("manifest", type=Path)
    preview.add_argument("--output", type=Path, required=True)

    apply = subparsers.add_parser(
        "apply",
        help="Atomically apply the exact reviewed preview plan.",
    )
    apply.add_argument("manifest", type=Path)
    apply.add_argument("--plan-hash", required=True)
    apply.add_argument("--actor-telegram-id", type=int, required=True)
    return parser


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


async def _validate(args: argparse.Namespace) -> dict[str, Any]:
    manifest = load_food_catalog_manifest(args.manifest)
    pending = any(
        decision.action == "create"
        and decision.create is not None
        and decision.create.validation.kind == "pending_usda"
        for decision in manifest.decisions
    )
    settings = get_settings()
    if pending and not settings.usda_api_key:
        raise FoodCatalogImportError(
            "USDA_API_KEY is required while the manifest has pending_usda creates"
        )
    service = FoodCatalogImportService()
    if pending:
        provider = UsdaFoodDataProvider(
            api_key=settings.usda_api_key or "",
            limit=settings.external_food_search_limit,
        )
        report = await service.validate_usda(manifest, provider)
    else:
        report = await service.validate_usda(
            manifest,
            UsdaFoodDataProvider(api_key="", limit=0),
        )
    _write_json(args.output, report)
    return report


async def _preview(args: argparse.Namespace) -> dict[str, Any]:
    manifest = load_food_catalog_manifest(args.manifest)
    async with AsyncSessionFactory() as session:
        service = FoodCatalogImportService()
        report = await service.preview(session, manifest)
    _write_json(args.output, report)
    return report


async def _apply(args: argparse.Namespace) -> dict[str, Any]:
    manifest = load_food_catalog_manifest(args.manifest)
    async with AsyncSessionFactory() as session, session.begin():
        service = FoodCatalogImportService()
        return await service.apply(
            session,
            manifest,
            expected_plan_hash=args.plan_hash,
            actor_telegram_id=args.actor_telegram_id,
        )


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "validate":
        return await _validate(args)
    if args.command == "preview":
        return await _preview(args)
    return await _apply(args)


def main(argv: list[str] | None = None) -> int:
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = _parser().parse_args(argv)
    try:
        if sys.platform == "win32":
            loop = asyncio.SelectorEventLoop(selectors.SelectSelector())
            try:
                result = loop.run_until_complete(_run(args))
            finally:
                loop.close()
        else:
            result = asyncio.run(_run(args))
    except FoodCatalogImportError as exc:
        print(f"food catalog import failed: {exc}", file=sys.stderr)
        return 2
    validation_failed = args.command == "validate" and bool(result.get("issues"))
    preview_failed = args.command == "preview" and bool(
        result.get("conflicts") or result.get("blocked")
    )
    if args.command == "apply":
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    elif validation_failed or preview_failed:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
