"""Builds the focused context the LLM sees for one target function (never the whole repo)."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.indexer.codemap import CodeMap, FunctionInfo
from app.indexer.static import StaticIssue

MAX_FILE_LINES_FOR_FULL_CONTEXT = 350


def import_path(rel: str) -> str:
    """src/pkg/mod.py -> pkg.mod ; pkg/__init__.py -> pkg"""
    parts = list(Path(rel).with_suffix("").parts)
    if parts and parts[0] in ("src", "lib", "python"):
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def numbered(text: str, start: int = 1) -> str:
    return "\n".join(f"{i:>5} | {line}" for i, line in enumerate(text.splitlines(), start))


@dataclass
class TestIndex:
    __test__ = False  # not a pytest test class
    root: Path
    files: list[str]
    _cache: dict[str, str] = field(default_factory=dict, repr=False)

    def _text(self, rel: str) -> str:
        if rel not in self._cache:
            try:
                self._cache[rel] = (self.root / rel).read_text(encoding="utf-8", errors="replace")[:200_000]
            except OSError:
                self._cache[rel] = ""
        return self._cache[rel]

    def related(self, src_rel: str, symbol: str, limit: int = 5) -> list[str]:
        mod = import_path(src_rel)
        last = mod.rsplit(".", 1)[-1] if mod else Path(src_rel).stem
        name = symbol.split(".")[-1]
        scored: list[tuple[int, str]] = []
        for f in self.files:
            t = self._text(f)
            score = 0
            if mod and mod in t:
                score += 3
            if re.search(rf"\b{re.escape(last)}\b", t):
                score += 1
            if re.search(rf"\b{re.escape(name)}\b", t):
                score += 2
            if score:
                scored.append((score, f))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [f for _, f in scored[:limit]]

    def example(self, rel: str, max_lines: int = 45) -> str:
        return "\n".join(self._text(rel).splitlines()[:max_lines])

    def test_dir(self) -> str:
        for f in self.files:
            parts = Path(f).parts
            if len(parts) > 1 and parts[0] in ("tests", "test", "testing"):
                return parts[0]
        for f in self.files:
            return str(Path(f).parent) if Path(f).parent != Path(".") else "tests"
        return "tests"


@dataclass
class TargetContext:
    fn: FunctionInfo
    module: str
    function_src: str  # numbered
    file_excerpt: str  # numbered, whole file if small
    imports: str
    related_snippets: str
    static_notes: str
    related_tests: list[str]
    test_example: str
    class_docs: str = ""

    def render(self, include_file: bool = False) -> str:
        parts = [
            f"FILE: {self.fn.file}\nIMPORT PATH: {self.module}\nTARGET: {self.fn.qualname} (lines {self.fn.start_line}-{self.fn.end_line})",
            f"MODULE IMPORTS:\n{self.imports or '(none)'}",
            f"TARGET SOURCE:\n{self.function_src}",
        ]
        if include_file:
            parts.append(f"FILE CONTENT:\n{self.file_excerpt}")
        if self.class_docs:
            parts.append(f"CLASS CONTRACT (documented types/behaviour of attributes this method uses):\n{self.class_docs}")
        if self.related_snippets:
            parts.append(f"RELATED CODE (callers/callees):\n{self.related_snippets}")
        if self.static_notes:
            parts.append(f"STATIC ANALYSIS WARNINGS:\n{self.static_notes}")
        return "\n\n".join(parts)


def _doc_blocks(doc: str) -> list[str]:
    """Split a docstring into blocks: one per ':param x:' entry / paragraph."""
    blocks: list[str] = []
    cur: list[str] = []
    for line in doc.splitlines():
        starts_new = bool(re.match(r"\s*(:param |:ivar |:attr |\w+ ?(\(.*\))?:\s)", line)) or not line.strip()
        if starts_new and cur:
            blocks.append("\n".join(cur).strip())
            cur = []
        if line.strip():
            cur.append(line.rstrip())
    if cur:
        blocks.append("\n".join(cur).strip())
    return [b for b in blocks if b]


def class_contract(source: str, class_name: str, attrs: set[str], limit: int = 2500) -> str:
    """Docs and __init__ annotations of a class and its in-module base classes, filtered to the attributes
    a method actually uses. This is where contracts like 'envvar can be a string or a list' are written."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return ""
    classes = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
    chain: list[ast.ClassDef] = []
    todo = [class_name]
    while todo and len(chain) < 4:
        node = classes.get(todo.pop(0))
        if node is None or node in chain:
            continue
        chain.append(node)
        todo += [b.id for b in node.bases if isinstance(b, ast.Name)]
    out: list[str] = []
    for node in chain:
        init = next((n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == "__init__"), None)
        sig = []
        if init is not None:
            args = init.args.posonlyargs + init.args.args + init.args.kwonlyargs
            for a in args:
                if a.arg in attrs and a.annotation is not None:
                    sig.append(f"{a.arg}: {ast.unparse(a.annotation)}")
        docs = (ast.get_docstring(node) or "") + "\n\n" + ((ast.get_docstring(init) or "") if init else "")
        relevant = [b for b in _doc_blocks(docs) if any(re.search(rf"\b{re.escape(a)}\b", b) for a in attrs)]
        if sig or relevant:
            part = f"class {node.name}:"
            if sig:
                part += "\n  __init__ annotations: " + "; ".join(sig)
            if relevant:
                part += "\n  " + "\n  ".join(relevant).replace("\n", "\n  ")
            out.append(part)
    text = "\n".join(out)
    return text[:limit]


def build_context(root: Path, cm: CodeMap, key: str, static: list[StaticIssue], tests: TestIndex) -> TargetContext:
    fn = cm.functions[key]
    lines = (root / fn.file).read_text(encoding="utf-8").splitlines()
    fsrc = numbered("\n".join(lines[fn.start_line - 1 : fn.end_line]), fn.start_line)
    if len(lines) <= MAX_FILE_LINES_FOR_FULL_CONTEXT:
        excerpt = numbered("\n".join(lines))
    else:
        lo, hi = max(0, fn.start_line - 40), min(len(lines), fn.end_line + 40)
        excerpt = numbered("\n".join(lines[lo:hi]), lo + 1)
    # enclosing class header for methods
    if fn.is_method and "." in fn.qualname:
        cls = fn.qualname.split(".")[-2]
        for i, ln in enumerate(lines):
            if re.match(rf"\s*class\s+{re.escape(cls)}\b", ln):
                fsrc = f"(enclosing) {i + 1:>5} | {ln}\n" + fsrc
                break
    rel = cm.related(key)
    snippets: list[str] = []
    for k in rel["callers"][:3] + rel["callees"][:3]:
        other = cm.functions.get(k)
        if not other:
            continue
        try:
            olines = (root / other.file).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        body = olines[other.start_line - 1 : min(other.end_line, other.start_line + 14)]
        snippets.append(f"# {other.file}::{other.qualname}\n" + "\n".join(body))
    module_imports = "\n".join(cm.modules[fn.file].imports[:30]) if fn.file in cm.modules else ""
    contract = ""
    if fn.is_method and "." in fn.qualname:
        body = "\n".join(lines[fn.start_line - 1 : fn.end_line])
        attrs = set(re.findall(r"\bself\.(\w+)", body)) - {"__class__"}
        if attrs:
            contract = class_contract("\n".join(lines), fn.qualname.split(".")[-2], attrs)
    notes = "\n".join(f"line {s.line}: [{s.tool} {s.code}] {s.message}" for s in static[:10])
    related_tests = tests.related(fn.file, fn.qualname)
    example = tests.example(related_tests[0]) if related_tests else ""
    return TargetContext(fn, import_path(fn.file), fsrc, excerpt, module_imports, "\n\n".join(snippets),
                         notes, related_tests, example, contract)
