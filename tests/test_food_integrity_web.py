from __future__ import annotations

from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models.food_reviews import (
    FoodReviewProposal,
    FoodReviewProposalKind,
    FoodReviewProposalStatus,
    FoodReviewRun,
    FoodReviewRunStatus,
)
from app.models.foods import FoodItem, FoodSource, FoodState
from app.models.users import User, UserRole
from app.services.auth_service import AuthService, AuthSettings


def make_food(name: str, *, archived: bool = False) -> FoodItem:
    return FoodItem(
        canonical_name=name,
        state=FoodState.RAW,
        kcal_per_100g=Decimal("100"),
        protein_per_100g=Decimal("10"),
        fat_per_100g=Decimal("5"),
        carbs_per_100g=Decimal("4"),
        fiber_per_100g=Decimal("1"),
        source=FoodSource.MANUAL,
        confidence=Decimal("1"),
        is_archived=archived,
    )


@pytest.mark.asyncio
async def test_food_maintenance_and_review_pages_are_role_safe():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        secret_key="test-secret",
        database_url="sqlite+aiosqlite:///:memory:",
        gemini_api_key=None,
    )
    auth = AuthService(
        AuthSettings(secret_key="test-secret", admin_ids={42}, allowed_ids={42, 43})
    )
    async with session_factory() as session:
        admin = User(
            telegram_user_id=42,
            display_name="Admin",
            role=UserRole.ADMIN,
            is_active=True,
        )
        reader = User(
            telegram_user_id=43,
            display_name="Reader",
            role=UserRole.READONLY,
            is_active=True,
        )
        active = make_food("Active oats")
        archived = make_food("Archived oats", archived=True)
        target = make_food("Authoritative oats")
        session.add_all([admin, reader, active, archived, target])
        await session.flush()
        run = FoodReviewRun(
            period_key="2026-07",
            status=FoodReviewRunStatus.COMPLETED,
            candidate_count=1,
            proposal_count=1,
            deterministic_payload={
                "candidate_groups": [
                    {
                        "candidate_kind": "semantic_similarity",
                        "evidence": {"name_similarity": 0.9},
                        "foods": [],
                    }
                ]
            },
        )
        session.add(run)
        await session.flush()
        proposal = FoodReviewProposal(
            run_id=run.id,
            kind=FoodReviewProposalKind.SEMANTIC_DUPLICATE_MERGE,
            status=FoodReviewProposalStatus.PENDING,
            source_food_ids=[str(active.id)],
            suggested_target_id=target.id,
            confidence=0.9,
            reasoning="Likely duplicate",
            evidence={"name_similarity": 0.9},
            warnings=["Target nutrition remains authoritative"],
        )
        session.add(proposal)
        admin_token = await auth.create_web_session(session, user_id=admin.id)
        reader_token = await auth.create_web_session(session, user_id=reader.id)
        await session.commit()
        ids = {
            "active": active.id,
            "archived": archived.id,
            "target": target.id,
            "run": run.id,
            "proposal": proposal.id,
        }

    app = create_app(settings=settings, session_factory=session_factory)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        active_list = await client.get("/foods", cookies={"kbju_session": admin_token})
        assert active_list.status_code == 200
        assert "Active oats" in active_list.text
        assert "Archived oats" not in active_list.text
        archived_list = await client.get(
            "/foods?view=archived", cookies={"kbju_session": admin_token}
        )
        assert "Archived oats" in archived_list.text
        assert "Active oats" not in archived_list.text

        reader_detail = await client.get(
            f"/foods/{ids['active']}", cookies={"kbju_session": reader_token}
        )
        assert reader_detail.status_code == 200
        assert "Merge and permanently remove" not in reader_detail.text
        assert "Archive food" not in reader_detail.text
        assert (
            await client.get(
                "/admin/food-reviews", cookies={"kbju_session": reader_token}
            )
        ).status_code == 403

        report = await client.get(
            f"/admin/food-reviews/{ids['run']}",
            cookies={"kbju_session": admin_token},
        )
        assert report.status_code == 200
        assert "Likely duplicate" in report.text
        assert "Target nutrition remains authoritative" in report.text
        assert "review-target-badge" in report.text
        assert ">Suggested target<" in report.text
        assert ">kcal<" in report.text
        assert "Source IDs" not in report.text
        assert ">Evidence<" not in report.text
        assert f'id="proposal-{ids["proposal"]}"' in report.text
        assert "data-preserve-review-position" in report.text

        first_approve = await client.post(
            f"/admin/food-reviews/proposals/{ids['proposal']}/approve",
            data={"revision": "1"},
            cookies={"kbju_session": admin_token},
            follow_redirects=False,
        )
        assert first_approve.status_code == 303
        assert first_approve.headers["location"].endswith(
            f"#proposal-{ids['proposal']}"
        )
        confirmation = await client.get(
            first_approve.headers["location"], cookies={"kbju_session": admin_token}
        )
        assert "Final confirmation" in confirmation.text

        executed = await client.post(
            f"/admin/food-reviews/proposals/{ids['proposal']}/approve",
            data={"revision": "1", "confirmed": "true"},
            cookies={"kbju_session": admin_token},
            follow_redirects=False,
        )
        assert executed.status_code == 303
        assert executed.headers["location"].endswith(
            f"#proposal-{ids['proposal']}"
        )

    async with session_factory() as session:
        assert await session.get(FoodItem, ids["active"]) is None
        stored = await session.get(FoodReviewProposal, ids["proposal"])
        assert stored.status == FoodReviewProposalStatus.SUCCEEDED
    await engine.dispose()
