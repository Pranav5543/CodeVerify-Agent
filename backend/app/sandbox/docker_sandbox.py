"""Docker sandbox: the production backend.

Two containers share one bind-mounted workspace:
  * an *install* container with network access, used only to pip-install the repo's dependencies;
  * a long-lived *exec* container with ``network_mode=none`` where every test and patch runs.
Both run as an unprivileged user, drop all capabilities, forbid privilege escalation, and have
memory, CPU and process-count limits. Untrusted code never runs with network access... except the
repo's own install scripts (setup.py), which is why the install container gets no secrets and is
destroyed straight after.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from app.sandbox.base import ExecResult, Sandbox, clip

log = logging.getLogger(__name__)

WORKDIR = "/workspace"


class DockerSandbox(Sandbox):
    def __init__(self, workspace: Path, image: str, memory: str = "2g", cpus: float = 1.0, pids_limit: int = 512) -> None:
        super().__init__(workspace)
        self.owner = (1000, 1000)  # container user; host-side writes must stay writable inside the sandbox
        import docker  # imported lazily: not needed for the local backend

        self.client = docker.from_env()
        self.image = image
        self.common: dict[str, Any] = {
            "image": image,
            "working_dir": WORKDIR,
            "volumes": {str(workspace.resolve()): {"bind": WORKDIR, "mode": "rw"}},
            "mem_limit": memory,
            "memswap_limit": memory,
            "nano_cpus": int(cpus * 1e9),
            "pids_limit": pids_limit,
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges"],
            "user": "1000:1000",
            "tmpfs": {"/tmp": "rw,size=512m"},
            "environment": {"HOME": WORKDIR, "PYTHONDONTWRITEBYTECODE": "1",
                            "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PATH": f"{WORKDIR}/.pp-venv/bin:/usr/local/bin:/usr/bin:/bin"},
            "detach": True,
            "labels": {"app": "codeverify"},
        }
        self._exec_container = None

    @property
    def workdir(self) -> str:
        return WORKDIR

    def _container(self):  # type: ignore[no-untyped-def]
        if self._exec_container is None:
            self._exec_container = self.client.containers.run(
                command=["sleep", "infinity"], network_mode="none", **self.common
            )
        return self._exec_container

    def run(self, cmd: list[str], timeout: int, network: bool = False, env: dict[str, str] | None = None) -> ExecResult:
        start = time.monotonic()
        if network:
            return self._run_once_with_network(cmd, timeout, env, start)
        c = self._container()
        # `timeout` coreutils inside the container enforces the limit and kills the process tree.
        wrapped = ["timeout", "--signal=KILL", str(timeout), *cmd]
        res = c.exec_run(wrapped, workdir=WORKDIR, environment=env or {}, demux=True)
        out, err = res.output if isinstance(res.output, tuple) else (res.output, b"")
        code = res.exit_code if res.exit_code is not None else -1
        return ExecResult(code, clip((out or b"").decode("utf-8", "replace")),
                          clip((err or b"").decode("utf-8", "replace")), time.monotonic() - start,
                          timed_out=code in (124, 137))

    def _run_once_with_network(self, cmd: list[str], timeout: int, env: dict[str, str] | None, start: float) -> ExecResult:
        opts = dict(self.common)
        opts["environment"] = {**opts["environment"], **(env or {})}
        c = self.client.containers.run(command=cmd, network_mode="bridge", **opts)
        timed_out = False
        try:
            result = c.wait(timeout=timeout)
            code = int(result.get("StatusCode", -1))
        except Exception:  # requests ReadTimeout
            timed_out = True
            code = -9
            c.kill()
        logs = c.logs(stdout=True, stderr=True).decode("utf-8", "replace")
        c.remove(force=True)
        return ExecResult(code, clip(logs), "", time.monotonic() - start, timed_out)

    def close(self) -> None:
        if self._exec_container is not None:
            try:
                self._exec_container.remove(force=True)
            except Exception as e:  # pragma: no cover
                log.warning("failed to remove container: %s", e)
            self._exec_container = None


def cleanup_orphans() -> int:
    """Remove sandbox containers left behind by a crashed worker. Call on worker start."""
    import docker

    client = docker.from_env()
    removed = 0
    for c in client.containers.list(all=True, filters={"label": "app=codeverify"}):
        c.remove(force=True)
        removed += 1
    return removed
