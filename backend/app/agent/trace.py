"""Locate the code an issue is about by running the issue's own example and recording which functions run.

Name matching alone picks the wrong code when an issue talks about the public API (``arrow.get``) but the
bug sits deeper (the parser). Executing the reproduction and recording the call path, as AutoCodeRover-style
tools do with test spectra, finds the code that actually ran.
"""

from __future__ import annotations

import ast
import json
import logging
import re
import uuid
from dataclasses import dataclass, field

from app.indexer.codemap import CodeMap
from app.sandbox.base import Sandbox

log = logging.getLogger(__name__)

_FENCE = re.compile(r"```([A-Za-z0-9_+-]*)[^\n]*\n(.*?)```", re.S)
_NON_PYTHON = {"text", "txt", "output", "console", "shell", "bash", "sh", "wikitext", "json", "yaml", "toml",
               "ini", "diff", "html", "xml", "sql", "csv", "markdown", "md", "rst", "pytb", "traceback"}
TRACE_DIR = ".pp-results"

# Runs inside the sandbox: execute the snippet with a profiler and dump which functions ran.
_RUNNER = r'''
import json, os, signal, sys, threading, traceback
root = os.path.realpath(sys.argv[1]); src_path = sys.argv[2]; out_path = sys.argv[3]
skip = (os.sep + ".pp-", os.sep + "site-packages" + os.sep + "_pytest", os.sep + "lib" + os.sep + "python")
counts = {}
def prof(frame, event, arg):
    if event != "call":
        return
    co = frame.f_code
    fn = co.co_filename
    key = (fn, co.co_firstlineno, getattr(co, "co_qualname", co.co_name))
    counts[key] = counts.get(key, 0) + 1
def stop(*_):
    raise TimeoutError("reproduction timed out")
signal.signal(signal.SIGALRM, stop); signal.alarm(int(sys.argv[4]))
code = open(src_path, encoding="utf-8").read()
error = None
sys.setprofile(prof); threading.setprofile(prof)
try:
    exec(compile(code, "<issue-example>", "exec"), {"__name__": "__main__"})
except BaseException as e:  # noqa: BLE001 - the example is expected to fail sometimes
    error = "".join(traceback.format_exception_only(type(e), e)).strip()[-500:]
finally:
    sys.setprofile(None); threading.setprofile(None); signal.alarm(0)
calls = []
for (fn, line, qual), n in counts.items():
    if not fn or fn.startswith("<"):
        continue
    real = os.path.realpath(fn)
    if "site-packages" in real:
        rel = real.split("site-packages" + os.sep, 1)[1]
    elif real.startswith(root + os.sep):
        rel = real[len(root) + 1:]
    else:
        continue
    if rel.startswith(".pp-"):
        continue
    calls.append([rel, line, qual, n])
json.dump({"calls": calls, "error": error}, open(out_path, "w"))
'''


@dataclass
class TraceResult:
    ran: bool
    executed: dict[str, int] = field(default_factory=dict)  # function key -> call count
    error: str | None = None
    snippet: str = ""


def _strip_prompts(block: str) -> str:
    """Doctest / REPL transcripts: keep the input lines, drop the printed output."""
    lines = block.splitlines()
    if not any(ln.lstrip().startswith(">>>") for ln in lines):
        return block
    out = []
    for ln in lines:
        s = ln.lstrip()
        if s.startswith(">>> ") or s == ">>>":
            out.append(s[4:])
        elif s.startswith("... ") or s == "...":
            out.append(s[4:])
    return "\n".join(out)


def extract_snippets(text: str, limit: int = 3) -> list[str]:
    """Runnable Python examples from an issue's code blocks (fenced, untagged or tagged python)."""
    found: list[str] = []
    for lang, body in _FENCE.findall(text):
        if lang.lower() in _NON_PYTHON:
            continue
        code = _strip_prompts(body).strip()
        if not code or ("import " not in code and "(" not in code):
            continue
        try:
            ast.parse(code)
        except SyntaxError:
            continue
        if code not in found:
            found.append(code)
        if len(found) >= limit:
            break
    return found


def _map_calls(cm: CodeMap, calls: list[list]) -> dict[str, int]:
    """Profiler records (file, first line, qualname, count) -> code-map function keys."""
    by_file: dict[str, list] = {}
    for fn in cm.functions.values():
        by_file.setdefault(fn.file, []).append(fn)
    files = list(by_file)
    out: dict[str, int] = {}
    for rel, line, qual, n in calls:
        rel = str(rel).replace("\\", "/")
        cands = by_file.get(rel)
        if cands is None:  # installed copy (site-packages/pkg/mod.py) -> repo file (src/pkg/mod.py)
            match = [f for f in files if f == rel or f.endswith("/" + rel)]
            if len(match) != 1:
                continue
            cands = by_file[match[0]]
        if str(qual).endswith("<module>"):  # importing a module is not running its functions
            continue
        fn = next((f for f in cands if f.qualname == qual), None)
        if fn is None:  # decorators shift co_firstlineno; lambdas/comprehensions belong to their function
            inside = [f for f in cands if f.start_line - 5 <= int(line) <= f.end_line]
            fn = min(inside, key=lambda f: f.end_line - f.start_line) if inside else None  # innermost
        if fn is not None:
            out[fn.key] = out.get(fn.key, 0) + int(n)
    return out


def trace_issue(sb: Sandbox, cm: CodeMap, issue_text: str, timeout: int = 60) -> TraceResult:
    """Run the issue's code examples in the sandbox (no network) and return the functions that ran."""
    snippets = extract_snippets(issue_text)
    if not snippets:
        return TraceResult(False)
    tag = uuid.uuid4().hex[:8]
    runner = f"{TRACE_DIR}/trace_{tag}.py"
    sb.write(runner, _RUNNER)
    executed: dict[str, int] = {}
    errors: list[str] = []
    ran = False
    try:
        for i, code in enumerate(snippets):
            src, out = f"{TRACE_DIR}/example_{tag}_{i}.py", f"{TRACE_DIR}/trace_{tag}_{i}.json"
            sb.write(src, code)
            res = sb.run([sb.python, f"{sb.workdir}/{runner}", sb.workdir, f"{sb.workdir}/{src}",
                          f"{sb.workdir}/{out}", str(max(5, timeout - 5))], timeout=timeout)
            try:
                data = json.loads(sb.read(out))
            except (OSError, ValueError):
                log.info("issue example %d produced no trace: %s", i, res.tail(500))
                continue
            finally:
                sb.delete(src)
                sb.delete(out)
            ran = True
            for k, n in _map_calls(cm, data.get("calls") or []).items():
                executed[k] = executed.get(k, 0) + n
            if data.get("error"):
                errors.append(str(data["error"]))
    finally:
        sb.delete(runner)
    return TraceResult(ran, executed, "\n".join(errors) or None, "\n\n".join(snippets))
