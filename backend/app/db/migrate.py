"""Run the release schema migration before starting a production worker."""

import asyncio

from app.config import get_settings
from app.db.session import engine, init_db


async def main() -> None:
    get_settings().validate_startup()
    try:
        await init_db()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
