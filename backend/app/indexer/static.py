"""Static checkers. These read code only (never execute it), so they run on the host, not in the sandbox."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# Bug-oriented rule set. Pure style rules are excluded on purpose: they are noise for this tool.
RUFF_RULES = [
    "E9",  # syntax errors
    "F",  # pyflakes: undefined names, unused vars, bad format strings ...
    "B",  # bugbear: mutable defaults, loop-var closures, assert False, ...
    "BLE",  # blind except
    "S",  # security (bandit rules)
    "PLE",  # pylint errors
    "PLW",  # pylint warnings (e.g. redefined loop vars)
    "RUF006",  # dangling asyncio task
    "RUF012",  # mutable class default
    "ASYNC",
    "DTZ",  # naive datetimes
    "PERF",
]
IGNORED = ["S101", "F401", "F403", "F405", "F841", "PLW2901", "PERF203", "PERF401"]

SEVERITY_WEIGHT = {"high": 3.0, "medium": 1.5, "low": 0.5}


@dataclass
class StaticIssue:
    tool: str
    code: str
    message: str
    file: str
    line: int
    severity: str  # high | medium | low

    def to_dict(self) -> dict[str, object]:
        return self.__dict__.copy()


def _ruff_severity(code: str) -> str:
    if code.startswith(("E9", "F82", "F63", "F7", "PLE", "S6", "S3", "S5", "B0")):
        return "high"
    if code.startswith(("S", "B", "BLE", "ASYNC", "DTZ", "F", "RUF")):
        return "medium"
    return "low"


def run_ruff(root: Path, files: list[str], timeout: int = 600) -> list[StaticIssue]:
    exe = shutil.which("ruff")
    if not exe or not files:
        return []
    issues: list[StaticIssue] = []
    for i in range(0, len(files), 400):  # chunk to stay under ARG_MAX on huge repos
        chunk = files[i : i + 400]
        cmd = [exe, "check", "--isolated", "--no-cache", "--exit-zero", "--output-format", "json",
               "--select", ",".join(RUFF_RULES), "--ignore", ",".join(IGNORED), *chunk]
        try:
            proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=timeout)
            data = json.loads(proc.stdout or "[]")
        except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
            log.warning("ruff failed: %s", e)
            continue
        for d in data:
            code = d.get("code") or "E999"
            fname = Path(d["filename"])
            rel = fname.relative_to(root.resolve()).as_posix() if fname.is_absolute() else fname.as_posix()
            issues.append(StaticIssue("ruff", code, d.get("message", ""), rel,
                                      d.get("location", {}).get("row", 1), _ruff_severity(code)))
    return issues


def run_pyright(root: Path, files: list[str], timeout: int = 900) -> list[StaticIssue]:
    """Optional: only errors that usually indicate real bugs (missing attrs, wrong arg counts)."""
    exe = shutil.which("pyright")
    if not exe or not files:
        return []
    keep = {"reportAttributeAccessIssue", "reportCallIssue", "reportArgumentType",
            "reportOptionalMemberAccess", "reportOptionalSubscript", "reportIndexIssue",
            "reportPossiblyUnbound", "reportReturnType"}
    try:
        proc = subprocess.run([exe, "--outputjson", *files[:2000]], cwd=root, capture_output=True,
                              text=True, timeout=timeout)
        data = json.loads(proc.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        log.warning("pyright failed: %s", e)
        return []
    out: list[StaticIssue] = []
    for d in data.get("generalDiagnostics", []):
        rule = d.get("rule", "")
        if d.get("severity") != "error" or rule not in keep:
            continue
        rel = Path(d["file"]).resolve().relative_to(root.resolve()).as_posix()
        sev = "high" if rule in ("reportPossiblyUnbound", "reportOptionalMemberAccess") else "medium"
        out.append(StaticIssue("pyright", rule, d.get("message", "")[:300], rel,
                               d["range"]["start"]["line"] + 1, sev))
    return out


def run_static(root: Path, files: list[str]) -> list[StaticIssue]:
    return run_ruff(root, files) + run_pyright(root, files)


def lint_file_errors(root: Path, rel: str) -> list[str]:
    """Errors that make a patch unacceptable: syntax errors and undefined names."""
    exe = shutil.which("ruff")
    if not exe:
        return []
    proc = subprocess.run([exe, "check", "--isolated", "--no-cache", "--exit-zero", "--output-format",
                           "json", "--select", "E9,F821,F822,F823,F63,F7", rel],
                          cwd=root, capture_output=True, text=True, timeout=120)
    try:
        return [f"{d['code']} line {d['location']['row']}: {d['message']}" for d in json.loads(proc.stdout or "[]")]
    except json.JSONDecodeError:
        return []
