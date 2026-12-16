"""Sandbox interface. All untrusted code (repo install, tests, agent patches) runs through this."""

from __future__ import annotations

import abc
import shutil
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    def tail(self, n: int = 4000) -> str:
        out = (self.stdout + ("\n" + self.stderr if self.stderr else "")).strip()
        return out[-n:]


MAX_OUTPUT = 200_000


def clip(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    return text[: MAX_OUTPUT // 4] + "\n...[output truncated]...\n" + text[-MAX_OUTPUT // 2 :]


class Sandbox(abc.ABC):
    """A workspace directory on the host plus a way to execute commands against it in isolation.

    Inside the sandbox the workspace is always visible at `self.workdir` (``/workspace`` for Docker,
    the host path for the local backend). Paths passed to `run` are relative to it.
    """

    VENV = ".pp-venv"
    owner: tuple[int, int] | None = None  # (uid, gid) that files written from the host must belong to

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace

    @property
    @abc.abstractmethod
    def workdir(self) -> str: ...

    @property
    def python(self) -> str:
        return f"{self.workdir}/{self.VENV}/bin/python"

    @abc.abstractmethod
    def run(self, cmd: list[str], timeout: int, network: bool = False, env: dict[str, str] | None = None) -> ExecResult:
        """Run a command. `network=True` is only used for dependency installation."""

    def close(self) -> None:  # noqa: B027 - optional hook
        pass

    # host-side file helpers (the workspace is a bind mount, so these are always consistent)
    def write(self, rel: str, content: str) -> None:
        p = self._safe(rel)
        missing = [d for d in reversed(p.parents) if d.is_relative_to(self.workspace.resolve()) and not d.exists()]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        if self.owner is not None:
            import os

            for path in [*missing, p]:
                try:
                    os.chown(path, *self.owner)
                except PermissionError:
                    break

    def read(self, rel: str) -> str:
        return self._safe(rel).read_text(encoding="utf-8")

    def delete(self, rel: str) -> None:
        p = self._safe(rel)
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()

    def _safe(self, rel: str) -> Path:
        p = (self.workspace / rel).resolve()
        if not p.is_relative_to(self.workspace.resolve()):
            raise ValueError(f"path escapes workspace: {rel}")
        return p

    def __enter__(self) -> Sandbox:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
