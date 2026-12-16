"""Worker entry points. Run with:  arq app.worker.tasks.WorkerSettings"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from arq.connections import RedisSettings

from app.core.config import get_settings
from app.core.logging import setup_logging
from app.worker.pipeline import recover_stuck_scans, run_scan

log = logging.getLogger(__name__)


def scan_job_sync(scan_id: str) -> None:
    run_scan(scan_id)


def eval_job_sync(run_id: str) -> None:
    from app.eval.runner import run_eval

    run_eval(run_id)


async def scan_job(ctx: dict[str, Any], scan_id: str) -> None:
    await asyncio.to_thread(scan_job_sync, scan_id)


async def eval_job(ctx: dict[str, Any], run_id: str) -> None:
    await asyncio.to_thread(eval_job_sync, run_id)


async def startup(ctx: dict[str, Any]) -> None:
    s = get_settings()
    setup_logging(s.log_level, json_logs=s.env == "prod")
    from app.db.session import init_db

    if s.env != "prod":
        init_db()
    if s.sandbox_backend == "docker":
        from app.sandbox.docker_sandbox import cleanup_orphans

        log.info("removed %d orphaned sandbox containers", cleanup_orphans())
    for scan_id in recover_stuck_scans():
        log.warning("re-queueing interrupted scan %s", scan_id)
        await ctx["redis"].enqueue_job("scan_job", scan_id, _job_id=f"scan_job:{scan_id}:retry")


class WorkerSettings:
    functions = [scan_job, eval_job]
    on_startup = startup
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 1  # one scan at a time per worker: free-tier rate limits and sandbox CPU
    job_timeout = 4 * 60 * 60
    keep_result = 3600
    max_tries = 2
