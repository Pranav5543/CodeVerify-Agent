"""Detect how a repo is installed and build its virtualenv inside the sandbox."""

from __future__ import annotations

import logging
import re
import shlex
import tomllib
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


# Huge frameworks (hundreds of MB to GBs, often with GPU builds). A repo's test extras sometimes pull them in
# through an "everything" extra; the tests that really need them are skipped or reported as errors instead.
HEAVY_PACKAGES = {
    "torch", "torchvision", "torchaudio", "tensorflow", "tensorflow-cpu", "tensorflow-gpu", "jax", "jaxlib",
    "mlx", "mlx-lm", "mlx-vlm", "transformers", "accelerate", "diffusers", "vllm", "xformers", "bitsandbytes",
    "onnxruntime", "onnxruntime-gpu", "paddlepaddle", "mxnet", "cupy", "triton", "deepspeed", "sentence-transformers",
    "opencv-python", "opencv-contrib-python", "pyspark", "ray", "llama-cpp-python",
}
_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[([^\]]*)\])?")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _is_test_like(name: str) -> bool:
    return name in TEST_EXTRAS or "test" in name.lower()


def _test_requirements(pyproject: Path) -> tuple[list[str], list[str], list[str]]:
    """(requirements of the test-like extras, test-like dependency groups, heavy packages left out).

    Parsed with tomllib, so dotted keys (``optional-dependencies.tests = [...]``) are found too. A
    self-reference such as ``mypkg[all]`` is followed only into extras that are themselves test-like, so an
    "everything" extra cannot drag GPU frameworks into a test run.
    """
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="replace"))
    except (tomllib.TOMLDecodeError, OSError):
        return [], [], []
    project = data.get("project") or {}
    own = _norm(str(project.get("name") or ""))
    extras: dict[str, list] = {_norm(k): v for k, v in (project.get("optional-dependencies") or {}).items()
                               if isinstance(v, list)}
    wanted = [_norm(e) for e in TEST_EXTRAS if _norm(e) in extras]
    wanted += [e for e in extras if e not in wanted and _is_test_like(e)]
    reqs: list[str] = []
    skipped: list[str] = []
    seen: set[str] = set()
    todo = list(wanted)
    while todo:
        extra = todo.pop(0)
        if extra in seen:
            continue
        seen.add(extra)
        for req in extras.get(extra, []):
            if not isinstance(req, str):
                continue
            m = _REQ_NAME.match(req)
            if not m:
                continue
            name = _norm(m.group(1))
            if own and name == own:  # mypkg[test,all]: follow only the test-like extras
                todo += [_norm(x) for x in (m.group(2) or "").split(",") if _is_test_like(_norm(x.strip()))]
                continue
            if name in HEAVY_PACKAGES:
                skipped.append(name)
                continue
            if req not in reqs:
                reqs.append(req)
    groups = [g for g in (data.get("dependency-groups") or {}) if _is_test_like(str(g))]
    ordered_groups = [g for g in TEST_EXTRAS if g in groups] + [g for g in groups if g not in TEST_EXTRAS]
    return reqs, ordered_groups, sorted(set(skipped))


def detect_strategy(root: Path) -> list[str]:
    """Return the ordered list of shell steps that install the project and its test dependencies."""
    steps: list[str] = []
    pyproject = root / "pyproject.toml"
    has_pkg = pyproject.exists() or (root / "setup.py").exists() or (root / "setup.cfg").exists()
    reqs, groups, _ = _test_requirements(pyproject) if pyproject.exists() else ([], [], [])
    if has_pkg:
        steps.append("pip install -e . || pip install .")
    if reqs:
        quoted = " ".join(shlex.quote(r) for r in reqs)
        # all at once; if that fails (one bad pin, a platform-only wheel), one by one so the rest still land
        steps.append(f"pip install {quoted} || for r in {quoted}; do pip install \"$r\" || true; done")
    req_candidates = [
        "requirements.txt", "requirements-dev.txt", "requirements_dev.txt", "requirements-test.txt",
        "requirements_test.txt", "test-requirements.txt", "dev-requirements.txt",
        "requirements/test.txt", "requirements/tests.txt", "requirements/dev.txt",
        "tests/requirements.txt", "requirements/testing.txt",
    ]
    for rel in req_candidates:
        if (root / rel).exists():
            steps.append(f"pip install -r {shlex.quote(rel)} || true")
    for group in groups[:2]:
        steps.append(f"pip install --group {shlex.quote(group)} 2>/dev/null || true")
    steps.append(f"pip install {TEST_TOOLS}")
    return steps


# import name -> PyPI name, for the common cases where they differ
MODULE_TO_PACKAGE = {
    "yaml": "pyyaml", "PIL": "pillow", "cv2": "opencv-python", "bs4": "beautifulsoup4",
    "dateutil": "python-dateutil", "sklearn": "scikit-learn", "attr": "attrs", "Crypto": "pycryptodome",
    "dotenv": "python-dotenv", "tf": "tensorflow", "jwt": "pyjwt", "serial": "pyserial", "magic": "python-magic",
    "pkg_resources": "setuptools", "google.protobuf": "protobuf", "OpenSSL": "pyopenssl",
}
_MISSING_RE = re.compile(r"No module named '([A-Za-z0-9_.]+)'")


def missing_packages(output: str, limit: int = 5) -> list[str]:
    """PyPI names for modules a test run could not import ("No module named 'x'")."""
    out: list[str] = []
    for mod in _MISSING_RE.findall(output):
        top = mod if mod in MODULE_TO_PACKAGE else mod.split(".")[0]
        if top.startswith("_"):
            continue
        pkg = MODULE_TO_PACKAGE.get(top, top.replace("_", "-"))
        if _norm(pkg) in HEAVY_PACKAGES:
            continue
        if pkg not in out:
            out.append(pkg)
    return out[:limit]


def install_packages(sb: Sandbox, packages: list[str], timeout: int = 300) -> bool:
    if not packages:
        return False
    res = sb.run([sb.python, "-m", "pip", "install", "-q", *packages], timeout=timeout, network=True)
    if not res.ok:
        log.info("could not install %s: %s", packages, res.tail(500))
    return res.ok


def setup_environment(sb: Sandbox, root: Path, timeout: int) -> SetupResult:
    steps = detect_strategy(root)
    venv = f"{sb.workdir}/{sb.VENV}"
    script = " && ".join(
        [f"python3 -m venv {venv}", f". {venv}/bin/activate",
         # the workspace has no .git, so setuptools-scm / hatch-vcs cannot read a version from tags
         "export SETUPTOOLS_SCM_PRETEND_VERSION=${SETUPTOOLS_SCM_PRETEND_VERSION:-0.0.0}",
         "pip install -q -U pip setuptools wheel",
         *[f"( {s} )" for s in steps]]
    )
    res = sb.run(["sh", "-c", script], timeout=timeout, network=True)
    if not res.ok:
        return SetupResult(False, steps, res.tail(3000), res.duration_s)
    check = sb.run([sb.python, "-c", "import pytest; print(pytest.__version__)"], timeout=60)
    return SetupResult(check.ok, steps, (res.tail(1500) + "\n" + check.tail(500)).strip(), res.duration_s)
