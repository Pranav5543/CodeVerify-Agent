"""Run pytest inside the sandbox and parse results from JUnit XML (robust across pytest versions)."""

from __future__ import annotations

import json
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import defusedxml.ElementTree as SafeET  # the XML is written by untrusted code

from app.sandbox.base import ExecResult, Sandbox

RESULT_DIR = ".pp-results"


@dataclass
class TestRun:
    __test__ = False  # not a pytest test class
    exec: ExecResult
    passed: set[str] = field(default_factory=set)
    failed: dict[str, str] = field(default_factory=dict)  # test id -> failure text
    errors: dict[str, str] = field(default_factory=dict)  # collection/setup errors
    skipped: set[str] = field(default_factory=set)
    parsed: bool = False

    @property
    def collected(self) -> int:
        return len(self.passed) + len(self.failed) + len(self.errors) + len(self.skipped)

    @property
    def all_passed(self) -> bool:
        return self.parsed and not self.failed and not self.errors and bool(self.passed)

    def summary(self) -> dict[str, int | bool]:
        return {"passed": len(self.passed), "failed": len(self.failed), "errors": len(self.errors),
                "skipped": len(self.skipped), "timed_out": self.exec.timed_out}


def _parse_junit(xml_text: str) -> tuple[set[str], dict[str, str], dict[str, str], set[str]]:
    passed: set[str] = set()
    failed: dict[str, str] = {}
    errors: dict[str, str] = {}
    skipped: set[str] = set()
    root = SafeET.fromstring(xml_text)
    for tc in root.iter("testcase"):
        cls = tc.get("classname", "")
        name = tc.get("name", "")
        tid = f"{cls}::{name}" if cls else name
        f = tc.find("failure")
        e = tc.find("error")
        s = tc.find("skipped")
        if f is not None:
            failed[tid] = ((f.get("message") or "") + "\n" + (f.text or ""))[-3000:]
        elif e is not None:
            errors[tid] = ((e.get("message") or "") + "\n" + (e.text or ""))[-3000:]
        elif s is not None:
            skipped.add(tid)
        else:
            passed.add(tid)
    return passed, failed, errors, skipped


def run_pytest(
    sb: Sandbox,
    targets: list[str] | None,
    timeout: int,
    per_test_timeout: int = 60,
    extra_args: list[str] | None = None,
    coverage: bool = False,
) -> TestRun:
    report = f"{RESULT_DIR}/{uuid.uuid4().hex}.xml"
    args = [sb.python, "-m"]
    if coverage:
        args += ["coverage", "run", f"--data-file={RESULT_DIR}/.coverage", "-m"]
    args += ["pytest", "-q", "-p", "no:cacheprovider", "-p", "no:randomly", f"--junitxml={report}",
             f"--timeout={per_test_timeout}", "-o", "junit_family=xunit1", "--no-header", "-rN",
             # newer pytest + repo's `filterwarnings=error` would turn pytest's own deprecations into errors
             "-W", "ignore::pytest.PytestDeprecationWarning",
             # one test module that fails to import must not hide the results of all the others
             "--continue-on-collection-errors",
             *(extra_args or []), *(targets or [])]
    sb.write(f"{RESULT_DIR}/.keep", "")
    res = sb.run(args, timeout=timeout)
    run = TestRun(exec=res)
    try:
        xml_text = sb.read(report)
        run.passed, run.failed, run.errors, run.skipped = _parse_junit(xml_text)
        run.parsed = True
    except (OSError, ET.ParseError, ValueError):
        run.parsed = False
    finally:
        sb.delete(report)
    return run


def coverage_lines(sb: Sandbox) -> dict[str, set[int]] | None:
    """Executed lines per file (relative paths) from the last coverage run."""
    out = f"{RESULT_DIR}/cov.json"
    res = sb.run([sb.python, "-m", "coverage", "json", f"--data-file={RESULT_DIR}/.coverage", "-o", out,
                  "--ignore-errors"], timeout=300)
    if not res.ok:
        return None
    try:
        data = json.loads(sb.read(out))
    except (OSError, json.JSONDecodeError):
        return None
    prefix = sb.workdir.rstrip("/") + "/"
    result: dict[str, set[int]] = {}
    for fname, info in data.get("files", {}).items():
        rel = fname[len(prefix):] if fname.startswith(prefix) else fname
        result[rel] = set(info.get("executed_lines", []))
    return result
