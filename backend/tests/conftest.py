from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="pp-test-"))
os.environ.setdefault("ENV", "test")
os.environ["DATA_DIR"] = str(_TMP / "data")
os.environ["DATABASE_URL"] = f"sqlite:///{_TMP / 'test.db'}"
os.environ["QUEUE_MODE"] = "inline"
os.environ["SANDBOX_BACKEND"] = "local"
os.environ["LLM_CACHE"] = "false"
os.environ["ADMIN_TOKEN"] = "test-admin"

from app.db.session import init_db  # noqa: E402

init_db()

CALC = '''"""Small numeric helpers."""


def average(values):
    """Return the mean of values; an empty input returns 0.0."""
    total = 0
    for v in values:
        total += v
    return total / len(values)


def clamp(x, lo, hi):
    """Clamp x into [lo, hi]."""
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x
'''

TESTS = '''from pkg.calc import average, clamp


def test_average():
    assert average([1, 2, 3]) == 2


def test_clamp():
    assert clamp(5, 0, 3) == 3
    assert clamp(-1, 0, 3) == 0
'''

PYPROJECT = '''[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"

[project]
name = "pkg"
version = "0.1.0"

[tool.setuptools]
packages = ["pkg"]
'''


@pytest.fixture(scope="session")
def fixture_repo() -> str:
    """A tiny git repo with one planted bug (average([]) raises ZeroDivisionError)."""
    root = _TMP / "fixture_repo"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "calc.py").write_text(CALC)
    (root / "tests" / "test_calc.py").write_text(TESTS)
    (root / "pyproject.toml").write_text(PYPROJECT)
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    for cmd in (["git", "init", "-q", "-b", "main"], ["git", "add", "."], ["git", "commit", "-qm", "initial"]):
        subprocess.run(cmd, cwd=root, check=True, env=env)
    return f"file://{root}"
