"""Seed and maintain the restaurant and dish catalog."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog_demo import _TARGET_RESTAURANTS, _generate_synthetic_catalog
from app.catalog_import import (
    CITY_COORDS as CITY_COORDS,
)
from app.catalog_import import (
    _backfill_official_courses_and_hours,
    _load_from_data_dir,
    _official_data_has_r001,
)
from app.catalog_import import (
    _catalog_course as _catalog_course,
)
from app.db.models import CartItem, Dish, GroupOrder, Order, Restaurant
from app.db.session import AsyncSessionLocal, init_db

logger = logging.getLogger(__name__)
_DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data"


async def seed_database(session: AsyncSession, data_dir: str | Path | None = None) -> dict[str, int]:
    target_dir = Path(data_dir) if data_dir is not None else _DEFAULT_DATA_DIR
    existing_r = int((await session.execute(select(func.count(Restaurant.id)))).scalar_one() or 0)
    if existing_r > 0:
        if _official_data_has_r001(target_dir):
            has_r001 = (
                await session.execute(select(Restaurant.id).where(Restaurant.id == "R001"))
            ).scalar_one_or_none() is not None
            if has_r001:
                await _backfill_official_courses_and_hours(session, target_dir)
            if not has_r001:
                references = sum([
                    int(await session.scalar(select(func.count(model.id))) or 0)
                    for model in (Order, CartItem, GroupOrder)
                ])
                if references:
                    logger.warning(
                        "Keeping the existing catalog because %d cart, order, or group records reference it.",
                        references,
                    )
                    existing_d = int((await session.execute(select(func.count(Dish.id)))).scalar_one() or 0)
                    return {"restaurants": existing_r, "dishes": existing_d, "skipped": 1}
                await session.execute(delete(Dish))
                await session.execute(delete(Restaurant))
                await session.flush()
                from_files = await _load_from_data_dir(session, target_dir)
                if from_files is not None:
                    return from_files
        elif existing_r >= _TARGET_RESTAURANTS:
            existing_d = int((await session.execute(select(func.count(Dish.id)))).scalar_one() or 0)
            return {"restaurants": existing_r, "dishes": existing_d, "skipped": 1}

    if existing_r >= _TARGET_RESTAURANTS:
        existing_d = int((await session.execute(select(func.count(Dish.id)))).scalar_one() or 0)
        return {"restaurants": existing_r, "dishes": existing_d, "skipped": 1}

    from_files = await _load_from_data_dir(session, target_dir)
    if from_files is not None:
        return from_files

    restaurants, dishes = _generate_synthetic_catalog()
    existing_r_ids = set((await session.execute(select(Restaurant.id))).scalars().all())
    existing_d_ids = set((await session.execute(select(Dish.id))).scalars().all())

    new_r = [r for r in restaurants if r.id not in existing_r_ids]
    new_d = [d for d in dishes if d.id not in existing_d_ids]

    if new_r:
        session.add_all(new_r)
        await session.flush()
    if new_d:
        session.add_all(new_d)
    await session.commit()

    return {"restaurants": len(new_r), "dishes": len(new_d), "skipped": 0}


async def _main() -> None:
    await init_db()
    async with AsyncSessionLocal() as session:
        stats = await seed_database(session)
    print(f"Seed complete: {stats}")


if __name__ == "__main__":
    asyncio.run(_main())
