"""Job queue abstraction: ARQ on Redis in production, an in-process thread in dev."""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

from app.core.config import get_settings

log = logging.getLogger(__name__)


@lru_cache
def _inline_pool() -> ThreadPoolExecutor:
    return ThreadPoolExecutor(max_workers=1, thread_name_prefix="pp-inline")


def _inline(fn_name: str, arg: str) -> None:
    from app.worker import tasks

    fn = getattr(tasks, f"{fn_name}_sync")
    _inline_pool().submit(fn, arg)


async def _arq_enqueue(fn_name: str, arg: str) -> None:
    from arq import create_pool
    from arq.connections import RedisSettings

    pool = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
    try:
        await pool.enqueue_job(fn_name, arg, _job_id=f"{fn_name}:{arg}")
    finally:
        await pool.close()


def enqueue(fn_name: str, arg: str) -> None:
    """fn_name: 'scan_job' | 'eval_job'."""
    if get_settings().queue_mode == "inline":
        _inline(fn_name, arg)
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(_arq_enqueue(fn_name, arg))
    else:  # called from inside an event loop (FastAPI sync endpoints run in a threadpool, so rare)
        loop.create_task(_arq_enqueue(fn_name, arg))
