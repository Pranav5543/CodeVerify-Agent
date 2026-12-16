"""Create the configured sandbox for a workspace."""

from __future__ import annotations

from pathlib import Path

from app.core.config import Settings
from app.sandbox.base import Sandbox


def _parse_mem(mem: str) -> int:
    units = {"k": 1024, "m": 1024**2, "g": 1024**3}
    mem = mem.strip().lower()
    return int(float(mem[:-1]) * units[mem[-1]]) if mem[-1] in units else int(mem)


def make_sandbox(settings: Settings, workspace: Path) -> Sandbox:
    if settings.sandbox_backend == "docker":
        from app.sandbox.docker_sandbox import DockerSandbox

        return DockerSandbox(workspace, settings.sandbox_image, settings.sandbox_memory,
                             settings.sandbox_cpus, settings.sandbox_pids_limit)
    from app.sandbox.local import LocalSandbox

    return LocalSandbox(workspace, memory_bytes=max(_parse_mem(settings.sandbox_memory), 2 * 1024**3))
