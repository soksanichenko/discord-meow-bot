"""Tests for the engine the bot builds at import time."""

import importlib.util
from types import ModuleType

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

import sources.lib.db
from sources.config import config

pytestmark = pytest.mark.integration


def _load_db_module() -> ModuleType:
    """Load a second copy of ``sources.lib.db``, leaving the shared one untouched."""
    spec = importlib.util.spec_from_file_location(
        'db_under_test', sources.lib.db.__file__
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _backend_pid(engine: AsyncEngine) -> int:
    """Return the server process id behind a pooled connection."""
    async with engine.connect() as conn:
        return (await conn.execute(text('SELECT pg_backend_pid()'))).scalar_one()


async def test_query_succeeds_after_server_drops_the_connection(
    pg_async_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database restart kills pooled connections; the next query must not fail."""
    monkeypatch.setattr(config, 'async_db_url', pg_async_url)
    engine = _load_db_module().async_engine
    admin = create_async_engine(pg_async_url)
    try:
        dropped = await _backend_pid(engine)
        async with admin.connect() as conn:
            await conn.execute(
                text('SELECT pg_terminate_backend(:pid, 5000)'), {'pid': dropped}
            )

        assert await _backend_pid(engine) != dropped
    finally:
        await admin.dispose()
        await engine.dispose()
