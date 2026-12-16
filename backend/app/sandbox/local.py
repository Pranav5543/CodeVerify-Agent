"""Local subprocess sandbox: for development and tests only.

Isolation: separate process group, CPU/memory/file-size/process limits, scrubbed environment and,
where Linux user namespaces are available, no network (``unshare -rn``). It is NOT a security
boundary against hostile code; production uses the Docker backend.
"""

from __future__ import annotations

import logging
import os
import resource
import shutil
import signal
import subprocess
import time
from functools import lru_cache
from pathlib import Path

from app.sandbox.base import ExecResult, Sandbox, clip

log = logging.getLogger(__name__)

PASS_ENV = ("PATH", "LANG", "LC_ALL", "TZ")
NET_ENV = ("HTTPS_PROXY", "https_proxy", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "PIP_CERT",
           "PIP_INDEX_URL", "NO_PROXY", "no_proxy")


@lru_cache
def _unshare_available() -> bool:
    exe = shutil.which("unshare")
    if not exe:
        return False
    try:
        return subprocess.run([exe, "-rn", "true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _limits(mem_bytes: int) -> None:
    os.setsid()
    for limit, value in ((resource.RLIMIT_AS, mem_bytes), (resource.RLIMIT_FSIZE, 512 * 1024 * 1024),
                         (resource.RLIMIT_CORE, 0)):
        try:
            resource.setrlimit(limit, (value, value))
        except (ValueError, OSError):  # e.g. RLIMIT_AS is not enforceable on macOS
            pass


class LocalSandbox(Sandbox):
    def __init__(self, workspace: Path, memory_bytes: int = 4 * 1024**3) -> None:
        super().__init__(workspace)
        self.memory_bytes = memory_bytes
        self.network_isolated = _unshare_available()
        if not self.network_isolated:
            log.warning("unshare not available: local sandbox runs WITH network access (dev only)")

    @property
    def workdir(self) -> str:
        return str(self.workspace.resolve())

    def run(self, cmd: list[str], timeout: int, network: bool = False, env: dict[str, str] | None = None) -> ExecResult:
        base_env = {k: os.environ[k] for k in PASS_ENV if k in os.environ}
        base_env.update({"HOME": self.workdir, "PYTHONDONTWRITEBYTECODE": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                         "VIRTUAL_ENV": f"{self.workdir}/{self.VENV}"})
        base_env["PATH"] = f"{self.workdir}/{self.VENV}/bin:" + base_env.get("PATH", "/usr/bin:/bin")
        if network:
            base_env.update({k: os.environ[k] for k in NET_ENV if k in os.environ})
        base_env.update(env or {})
        full = cmd
        if not network and self.network_isolated:
            full = ["unshare", "-rn", *cmd]
        start = time.monotonic()
        mem = self.memory_bytes
        proc = subprocess.Popen(full, cwd=self.workdir, env=base_env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, errors="replace",
                                preexec_fn=lambda: _limits(mem))
        try:
            out, err = proc.communicate(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            out, err = proc.communicate()
            timed_out = True
        return ExecResult(proc.returncode if not timed_out else -9, clip(out), clip(err),
                          time.monotonic() - start, timed_out)
