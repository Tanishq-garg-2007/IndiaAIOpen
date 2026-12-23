"""Lock a group row before changing its state."""

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import GroupOrder


async def _lock_group(db: AsyncSession, code: str) -> GroupOrder | None:
    code = code.upper()
    await db.execute(
        update(GroupOrder).where(GroupOrder.share_code == code).values(id=GroupOrder.id)
    )
    return (await db.execute(
        select(GroupOrder).where(GroupOrder.share_code == code).execution_options(populate_existing=True)
    )).scalar_one_or_none()
