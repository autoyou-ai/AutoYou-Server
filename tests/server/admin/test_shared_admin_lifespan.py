"""The HTTP and HTTPS admin listeners share one content worker."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from routers.admin import _shared_admin_lifespan


@pytest.mark.asyncio
async def test_parallel_listeners_start_one_worker_and_stop_after_the_last_one():
    calls = []

    @asynccontextmanager
    async def previous(_app):
        yield

    async def shutdown():
        calls.append("jobs stopped")

    worker = SimpleNamespace(start=lambda: calls.append("worker started"),
                             stop=lambda: calls.append("worker stopped"))
    lifespan = _shared_admin_lifespan(previous, worker, SimpleNamespace(shutdown=shutdown))
    app = object()
    async with lifespan(app):
        async with lifespan(app):
            assert calls == ["worker started"]
        assert calls == ["worker started"]
    assert calls == ["worker started", "worker stopped", "jobs stopped"]
