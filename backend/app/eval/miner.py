"""Mine real, historical bug fixes from a repo's git history to build eval cases.

A commit qualifies when:
  * its message looks like a bug fix, it has a single parent and is after `since` (so the model is
    unlikely to have memorised the fix);
  * it changes 1-2 non-test Python files with at most `max_src_lines` changed lines, all inside functions;
  * it also adds or changes tests (these become the hidden "developer tests" used for grading).
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from app.indexer.churn import FIX_RE
from app.indexer.codemap import parse_module
from app.indexer.repo import SKIP_DIRS, is_test_path

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@", re.M)
ALLOWED_OTHER = re.compile(r"(^|/)(CHANGES|CHANGELOG|HISTORY|NEWS|changelog\.d|docs?/|\.changes/|changes/)", re.I)
EXCLUDE_MSG = re.compile(r"\b(typo|docs?|readme|lint|format|style|ci|revert|merge|bump|deps?)\b", re.I)


@dataclass
class MinedCase:
    fix_sha: str
    buggy_sha: str
    date: str
    message: str
    src_files: list[str]
    test_files: list[str]
    fixed_symbols: list[str] = field(default_factory=list)  # "file::qualname" in the buggy version
    src_lines_changed: int = 0


def _git(root: Path, *args: str, timeout: int = 120) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=timeout,
                          errors="replace").stdout


def changed_old_lines(root: Path, parent: str, sha: str, path: str) -> list[int]:
    diff = _git(root, "diff", "-U0", parent, sha, "--", path)
    lines: list[int] = []
    for m in HUNK_RE.finditer(diff):
        start, count = int(m.group(1)), int(m.group(2) or "1")
        lines.extend(range(start, start + count) if count else [start])
    return lines


def mine_cases(root: Path, since: str, max_cases: int, max_src_lines: int = 40, scan_limit: int = 4000) -> list[MinedCase]:
    # always mine from the remote default branch, whatever is currently checked out
    rev = "origin/HEAD" if _git(root, "rev-parse", "--verify", "--quiet", "origin/HEAD").strip() else "HEAD"
    log_out = _git(root, "log", rev, "--no-merges", f"--since={since}", f"-n{scan_limit}", "--format=%H|%P|%cI|%s", timeout=300)
    cases: list[MinedCase] = []
    for line in log_out.splitlines():
        try:
            sha, parents, date, msg = line.split("|", 3)
        except ValueError:
            continue
        if " " in parents.strip() or not parents.strip():
            continue
        if not FIX_RE.search(msg) or EXCLUDE_MSG.search(msg):
            continue
        numstat = _git(root, "diff-tree", "--no-commit-id", "--numstat", "-r", sha)
        src: list[str] = []
        tests: list[str] = []
        src_lines = 0
        ok = True
        for row in numstat.splitlines():
            parts = row.split("\t")
            if len(parts) != 3:
                continue
            added, deleted, path = parts
            if added == "-":  # binary
                ok = False
                break
            if path.endswith(".py"):
                if any(p in SKIP_DIRS for p in Path(path).parts[:-1]):
                    ok = False
                    break
                if is_test_path(path):
                    tests.append(path)
                else:
                    src.append(path)
                    src_lines += int(added) + int(deleted)
            elif not ALLOWED_OTHER.search(path):
                ok = False
                break
        if not ok or not tests or not 1 <= len(src) <= 2 or src_lines > max_src_lines:
            continue
        parent = parents.strip()
        symbols: list[str] = []
        for path in src:
            old_src = _git(root, "show", f"{parent}:{path}")
            if not old_src:
                ok = False  # new file: nothing buggy to find
                break
            mod = parse_module(path, old_src)
            for ln in changed_old_lines(root, parent, sha, path):
                inner = [f for f in mod.functions if f.start_line <= ln <= f.end_line]
                if not inner:
                    continue
                best = min(inner, key=lambda f: f.loc)
                if best.key not in symbols:
                    symbols.append(best.key)
        if not ok or not symbols or len(symbols) > 3:
            continue
        cases.append(MinedCase(sha, parent, date, msg[:300], src, tests, symbols, src_lines))
        if len(cases) >= max_cases:
            break
    return cases
