"""Applying LLM search/replace edits safely, and producing unified diffs."""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.indexer.repo import is_test_path


class PatchError(Exception):
    pass


@dataclass
class AppliedPatch:
    originals: dict[str, str]  # rel path -> original content
    updated: dict[str, str]

    def diff(self) -> str:
        chunks = []
        for rel, old in self.originals.items():
            new = self.updated[rel]
            chunks.extend(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                               fromfile=f"a/{rel}", tofile=f"b/{rel}", n=3))
        return "".join(chunks)

    def changed_lines(self) -> int:
        return sum(1 for ln in self.diff().splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---")))


def _normalize_ws(s: str) -> str:
    return "\n".join(line.rstrip() for line in s.splitlines())


def apply_edits(root: Path, edits: list[dict[str, Any]], allowed_files: set[str], max_files: int = 2) -> AppliedPatch:
    if not edits:
        raise PatchError("no edits returned")
    originals: dict[str, str] = {}
    updated: dict[str, str] = {}
    for e in edits:
        rel = str(e.get("file", "")).strip().lstrip("./")
        search, replace = e.get("search"), e.get("replace")
        if not isinstance(search, str) or not isinstance(replace, str) or not search.strip():
            raise PatchError("edit is missing search/replace text")
        if is_test_path(rel):
            raise PatchError(f"edits to test files are not allowed: {rel}")
        if rel not in allowed_files:
            raise PatchError(f"edit targets a file outside the allowed set: {rel}")
        path = (root / rel).resolve()
        if not path.is_relative_to(root.resolve()) or not path.exists():
            raise PatchError(f"file not found: {rel}")
        if rel not in updated:
            if len(updated) >= max_files:
                raise PatchError("fix touches too many files")
            originals[rel] = path.read_text(encoding="utf-8")
            updated[rel] = originals[rel]
        content = updated[rel]
        count = content.count(search)
        if count == 1:
            updated[rel] = content.replace(search, replace, 1)
            continue
        if count > 1:
            raise PatchError(f"search text appears {count} times in {rel}; include more context")
        # tolerate trailing-whitespace differences only
        norm_content, norm_search = _normalize_ws(content), _normalize_ws(search)
        if norm_content.count(norm_search) == 1:
            new = norm_content.replace(norm_search, _normalize_ws(replace), 1)
            updated[rel] = new + ("\n" if content.endswith("\n") else "")
            continue
        raise PatchError(f"search text not found in {rel}")
    for rel, text in updated.items():
        if text == originals[rel]:
            raise PatchError(f"edit made no change to {rel}")
        try:
            compile(text, rel, "exec")
        except SyntaxError as e:
            raise PatchError(f"patched {rel} has a syntax error: {e}") from e
    for rel, text in updated.items():
        (root / rel).write_text(text, encoding="utf-8")
    return AppliedPatch(originals, updated)


def revert(root: Path, patch: AppliedPatch | None) -> None:
    if patch is None:
        return
    for rel, text in patch.originals.items():
        (root / rel).write_text(text, encoding="utf-8")
