"""Git history signals: how often a file changes, and how often it was changed to fix a bug."""

from __future__ import annotations

import re
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

FIX_RE = re.compile(r"\b(fix(es|ed)?|bug|crash|regression|issue|error|broken|wrong|incorrect)\b", re.I)


@dataclass
class Churn:
    commits: Counter[str] = field(default_factory=Counter)
    fix_commits: Counter[str] = field(default_factory=Counter)
    max_commits: int = 1


def compute_churn(root: Path, since: str = "3 years ago", max_commits: int = 3000) -> Churn:
    """Uses only commit metadata (no blobs), so it is cheap even on blob-less partial clones."""
    churn = Churn()
    try:
        out = subprocess.run(
            ["git", "log", f"--since={since}", f"-n{max_commits}", "--no-merges", "--name-only",
             "--format=@@%s", "--", "*.py"],
            cwd=root, capture_output=True, text=True, timeout=300,
        ).stdout
    except subprocess.TimeoutExpired:
        return churn
    is_fix = False
    for line in out.splitlines():
        if line.startswith("@@"):
            is_fix = bool(FIX_RE.search(line[2:]))
        elif line.strip():
            churn.commits[line.strip()] += 1
            if is_fix:
                churn.fix_commits[line.strip()] += 1
    churn.max_commits = max(churn.commits.values(), default=1)
    return churn
