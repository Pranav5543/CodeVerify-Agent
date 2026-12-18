"""Issue mode: read a GitHub issue and find the functions it is about.

The issue is untrusted text. It is only ever passed to the LLM as data and used to pick which
functions to look at; it never chooses files outside the cloned repository.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from app.indexer.codemap import CodeMap

ISSUE_URL_RE = re.compile(
    r"^https://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<name>[A-Za-z0-9_.-]+)/issues/(?P<number>\d+)/?(?:[#?].*)?$"
)
MAINTAINER_ROLES = {"OWNER", "MEMBER", "COLLABORATOR"}


class IssueError(Exception):
    pass


@dataclass
class IssueInfo:
    url: str
    owner: str
    repo: str
    number: int
    title: str = ""
    body: str = ""
    state: str = "open"
    comments: list[dict[str, str]] = field(default_factory=list)  # [{"role": ..., "body": ...}]

    @property
    def repo_url(self) -> str:
        return f"https://github.com/{self.owner}/{self.repo}"

    def text(self, limit: int = 6000) -> str:
        """The issue as plain text for prompts: title, body, then comments (maintainers marked)."""
        parts = [f"Issue #{self.number}: {self.title}", self.body.strip()]
        for c in self.comments:
            who = "MAINTAINER" if c["role"] in MAINTAINER_ROLES else "user"
            parts.append(f"--- comment by a {who} ---\n{c['body'].strip()}")
        out = "\n\n".join(p for p in parts if p)
        return out if len(out) <= limit else out[:limit] + "\n[issue truncated]"

    def to_dict(self) -> dict[str, Any]:
        return {"url": self.url, "owner": self.owner, "repo": self.repo, "number": self.number,
                "title": self.title, "state": self.state}


def parse_issue_url(url: str) -> IssueInfo | None:
    m = ISSUE_URL_RE.match(url.strip())
    if not m:
        return None
    return IssueInfo(url=f"https://github.com/{m['owner']}/{m['name']}/issues/{m['number']}",
                     owner=m["owner"], repo=m["name"], number=int(m["number"]))


def _get_json(url: str, token: str | None, timeout: int = 20) -> Any:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "codeverify-agent"}
    req = urllib.request.Request(url, headers=headers)  # noqa: S310 (always https://api.github.com)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed https host)
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise IssueError("Issue not found (is the repository public?)") from e
        if e.code == 403:
            raise IssueError("GitHub API rate limit reached; set GITHUB_TOKEN or try again later") from e
        raise IssueError(f"GitHub API error {e.code}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise IssueError(f"Could not reach GitHub: {e}") from e


def fetch_issue(info: IssueInfo, token: str | None = None, max_comments: int = 8) -> IssueInfo:
    token = token or os.environ.get("GITHUB_TOKEN") or None
    base = f"https://api.github.com/repos/{info.owner}/{info.repo}/issues/{info.number}"
    data = _get_json(base, token)
    if data.get("pull_request"):
        raise IssueError("That link is a pull request, not an issue")
    info.title = str(data.get("title") or "")
    info.body = str(data.get("body") or "")
    info.state = str(data.get("state") or "open")
    if int(data.get("comments") or 0) > 0:
        comments = _get_json(f"{base}/comments?per_page={max_comments}", token)
        info.comments = [{"role": str(c.get("author_association") or ""), "body": str(c.get("body") or "")[:2000]}
                         for c in comments if isinstance(c, dict)]
    return info


# ------------------------------------------------------------------------------- locating the code
_CODE_SPAN = re.compile(r"```.*?```|`[^`\n]+`", re.S)
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_CALL = re.compile(r"([A-Za-z_][A-Za-z0-9_.]*)\s*\(")
_TRACE_FN = re.compile(r'File "[^"]+", line \d+, in ([A-Za-z_][A-Za-z0-9_]*)')
_PATH = re.compile(r"[\w./-]+\.py\b")
# words issues use for branches and tools, not for functions, unless they appear as a call
_GENERIC_NAMES = {"main", "master", "dev", "develop", "trunk", "head", "latest", "stable", "release"}
# https://github.com/owner/repo/blob/<ref>/path/to/file.py#L10-L20
_BLOB = re.compile(r"github\.com/[\w.-]+/[\w.-]+/blob/[^/\s]+/([\w./-]+\.py)(?:#L(\d+)(?:-L(\d+))?)?")


def mentioned_names(text: str) -> dict[str, float]:
    """Identifier -> weight. Code spans, calls and traceback frames count; plain prose only if it looks like code."""
    weights: dict[str, float] = {}

    def add(name: str, w: float) -> None:
        for part in {name, name.rsplit(".", 1)[-1]}:
            weights[part] = weights.get(part, 0.0) + w

    for span in _CODE_SPAN.findall(text):
        for m in _CALL.finditer(span):
            add(m.group(1), 3.0)
        for m in _IDENT.finditer(span):
            add(m.group(0), 1.0)
    for m in _TRACE_FN.finditer(text):
        add(m.group(1), 4.0)
    prose = _CODE_SPAN.sub(" ", text)
    for m in _CALL.finditer(prose):
        add(m.group(1), 2.0)
    for m in _IDENT.finditer(prose):
        tok = m.group(0)
        if "_" in tok.strip("_") or "." in tok:
            add(tok, 1.0)
    return weights


def mentioned_files(text: str) -> set[str]:
    files = {p.lstrip("./") for p in _PATH.findall(_BLOB.sub(" ", text))}
    return files | {m.group(1) for m in _BLOB.finditer(text)}


def linked_lines(text: str) -> list[tuple[str, int, int]]:
    """Code the issue links to on GitHub: [(path, first line, last line)]."""
    out: list[tuple[str, int, int]] = []
    for m in _BLOB.finditer(text):
        if m.group(2):
            a = int(m.group(2))
            out.append((m.group(1), a, int(m.group(3) or a)))
    return out


def locate_functions(cm: CodeMap, text: str, limit: int = 3) -> list[tuple[str, float, str]]:
    """Functions the issue is most likely about: [(key, score, reason)], best first."""
    names = mentioned_names(text)
    files = mentioned_files(text)
    links = linked_lines(text)
    scored: list[tuple[str, float, str]] = []
    for key, fn in cm.functions.items():
        score = 0.0
        why: list[str] = []
        for path, a, b in links:
            if (fn.file == path or fn.file.endswith("/" + path)) and fn.start_line <= b and a <= fn.end_line:
                score += 6.0
                why.append(f"the issue links to {path}#L{a}")
                break
        if fn.qualname in names and "." in fn.qualname:
            score += 2 * names[fn.qualname]
            why.append(f"`{fn.qualname}` is named in the issue")
        elif fn.name in names and not fn.name.startswith("__") and not (
                fn.name in _GENERIC_NAMES and names[fn.name] < 3):  # "`main` branch" is not main()
            score += names[fn.name]
            why.append(f"`{fn.name}` is named in the issue")
        if any(fn.file == f or fn.file.endswith("/" + f) for f in files):
            score += 1.5
            why.append(f"{fn.file} is named in the issue")
        if score > 0:
            if fn.name.startswith("_"):
                score *= 0.8  # public API first: issues are written against it
            scored.append((key, score, "; ".join(why)))
    scored.sort(key=lambda x: (-x[1], len(x[0])))
    return scored[:limit]
