"""Detect how a repo is installed and build its virtualenv inside the sandbox."""

from __future__ import annotations

import logging
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from app.sandbox.base import Sandbox

log = logging.getLogger(__name__)

TEST_EXTRAS = ("test", "tests", "testing", "dev")
TEST_TOOLS = "pytest pytest-timeout pytest-cov coverage"


@dataclass
class SetupResult:
    ok: bool
    strategy: list[str] = field(default_factory=list)
    log_tail: str = ""
    duration_s: float = 0.0


def detect_strategy(root: Path) -> list[str]:
    """Return the ordered list of shell steps that install the project and its test dependencies."""
    steps: list[str] = []
    pyproject = root / "pyproject.toml"
    has_pkg = pyproject.exists() or (root / "setup.py").exists() or (root / "setup.cfg").exists()
    extras: list[str] = []
    if pyproject.exists():
        text = pyproject.read_text(encoding="utf-8", errors="replace")
        # [project.optional-dependencies] keys and PEP 735 [dependency-groups]
        for extra in TEST_EXTRAS:
            if re.search(rf"^\s*{extra}\s*=\s*\[", text, re.M):
                extras.append(extra)
    if has_pkg:
        if extras:
            steps.append(f'pip install -e ".[{extras[0]}]" || pip install -e .')
        else:
            steps.append("pip install -e . || pip install .")
    req_candidates = [
        "requirements.txt", "requirements-dev.txt", "requirements_dev.txt", "requirements-test.txt",
        "requirements_test.txt", "test-requirements.txt", "dev-requirements.txt",
        "requirements/test.txt", "requirements/tests.txt", "requirements/dev.txt",
        "tests/requirements.txt", "requirements/testing.txt",
    ]
    for rel in req_candidates:
        if (root / rel).exists():
            steps.append(f"pip install -r {shlex.quote(rel)} || true")
    if pyproject.exists() and "[dependency-groups]" in pyproject.read_text(encoding="utf-8", errors="replace"):
        steps.append("pip install --group test 2>/dev/null || pip install --group dev 2>/dev/null || true")
    steps.append(f"pip install {TEST_TOOLS}")
    return steps


def setup_environment(sb: Sandbox, root: Path, timeout: int) -> SetupResult:
    steps = detect_strategy(root)
    venv = f"{sb.workdir}/{sb.VENV}"
    script = " && ".join(
        [f"python3 -m venv {venv}", f". {venv}/bin/activate", "pip install -q -U pip setuptools wheel",
         *[f"( {s} )" for s in steps]]
    )
    res = sb.run(["sh", "-c", script], timeout=timeout, network=True)
    if not res.ok:
        return SetupResult(False, steps, res.tail(3000), res.duration_s)
    check = sb.run([sb.python, "-c", "import pytest; print(pytest.__version__)"], timeout=60)
    return SetupResult(check.ok, steps, (res.tail(1500) + "\n" + check.tail(500)).strip(), res.duration_s)
