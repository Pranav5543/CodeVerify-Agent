"""Code map: every function/method in the repo, with calls, complexity and a caller index (tree-sitter)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import tree_sitter_python as tspython
from tree_sitter import Language, Node, Parser

BRANCH_NODES = {
    "if_statement", "elif_clause", "for_statement", "while_statement", "try_statement",
    "except_clause", "with_statement", "conditional_expression", "boolean_operator",
    "match_statement", "case_clause", "list_comprehension", "dictionary_comprehension",
    "set_comprehension", "generator_expression",
}

# Calls that touch the outside world or parse untrusted input are where real bugs and vulns live.
RISKY_CALLS = {
    "open": 1.0, "eval": 3.0, "exec": 3.0, "compile": 1.0, "loads": 1.5, "load": 1.0,
    "system": 3.0, "popen": 3.0, "Popen": 2.5, "run": 0.8, "call": 0.5, "check_output": 2.0,
    "execute": 1.5, "executemany": 1.5, "urlopen": 1.5, "get": 0.2, "post": 0.8, "request": 1.0,
    "int": 0.4, "float": 0.4, "split": 0.3, "strptime": 1.0, "fromisoformat": 0.8, "decode": 0.6,
    "encode": 0.3, "join": 0.2, "unlink": 1.0, "remove": 0.6, "rmtree": 2.0, "chmod": 1.0,
    "deserialize": 1.5, "parse": 0.8, "format": 0.2, "mktemp": 2.0, "extractall": 2.5,
    "read": 0.4, "write": 0.4, "seek": 0.8, "sleep": 0.3, "acquire": 1.0, "release": 1.0,
}


@lru_cache
def _parser() -> Parser:
    return Parser(Language(tspython.language()))


@dataclass
class FunctionInfo:
    file: str
    qualname: str  # Class.method or func or outer.<locals>.inner
    name: str
    start_line: int  # 1-based inclusive
    end_line: int
    params: list[str]
    decorators: list[str]
    calls: list[str]
    complexity: int
    loc: int
    has_docstring: bool
    is_async: bool
    is_method: bool
    risky_call_score: float
    bare_excepts: int
    broad_excepts: int
    raises: int
    index_ops: int  # subscripts, division: frequent crash sources
    callers: list[str] = field(default_factory=list)  # filled later: "file::qualname"

    @property
    def key(self) -> str:
        return f"{self.file}::{self.qualname}"


@dataclass
class ModuleInfo:
    file: str
    imports: list[str]
    functions: list[FunctionInfo]
    parse_errors: bool


def _text(node: Node | None, src: bytes) -> str:
    return src[node.start_byte : node.end_byte].decode("utf-8", "replace") if node else ""


def _call_name(call: Node, src: bytes) -> str | None:
    fn = call.child_by_field_name("function")
    if fn is None:
        return None
    if fn.type == "identifier":
        return _text(fn, src)
    if fn.type == "attribute":
        attr = fn.child_by_field_name("attribute")
        return _text(attr, src) if attr else None
    return None


def _analyse_body(node: Node, src: bytes, info: FunctionInfo) -> None:
    stack = list(node.children)
    while stack:
        n = stack.pop()
        t = n.type
        if t in ("function_definition", "class_definition", "decorated_definition") and n is not node:
            continue  # nested defs are analysed as their own functions
        if t in BRANCH_NODES:
            info.complexity += 1
        if t == "call":
            name = _call_name(n, src)
            if name:
                info.calls.append(name)
                info.risky_call_score += RISKY_CALLS.get(name, 0.0)
        elif t == "except_clause":
            # `except:` has no type child; `except Exception:` is broad
            types = [c for c in n.children if c.type not in ("except", ":", "block", "comment")]
            if not types:
                info.bare_excepts += 1
            elif any(_text(c, src).split(" as ")[0].strip() in ("Exception", "BaseException") for c in types):
                info.broad_excepts += 1
        elif t == "raise_statement":
            info.raises += 1
        elif t == "subscript":
            info.index_ops += 1
        elif t == "binary_operator" and any(c.type in ("/", "//", "%") for c in n.children):
            info.index_ops += 1
        stack.extend(n.children)


def _params(fn: Node, src: bytes) -> list[str]:
    params = fn.child_by_field_name("parameters")
    out: list[str] = []
    if params is None:
        return out
    for c in params.named_children:
        if c.type == "identifier":
            out.append(_text(c, src))
        else:
            ident = next((g for g in c.named_children if g.type == "identifier"), None)
            if ident is not None:
                out.append(_text(ident, src))
    return out


def parse_module(rel_path: str, source: str) -> ModuleInfo:
    src = source.encode("utf-8")
    tree = _parser().parse(src)
    root = tree.root_node
    funcs: list[FunctionInfo] = []
    imports: list[str] = []

    for child in root.children:
        if child.type in ("import_statement", "import_from_statement"):
            imports.append(_text(child, src))

    def visit(node: Node, scope: list[str], in_class: bool, decorators: list[str]) -> None:
        for child in node.children:
            decos: list[str] = []
            target = child
            if child.type == "decorated_definition":
                decos = [_text(d, src).lstrip("@").split("(")[0] for d in child.children if d.type == "decorator"]
                target = child.child_by_field_name("definition") or child
            if target.type == "class_definition":
                name = _text(target.child_by_field_name("name"), src)
                body = target.child_by_field_name("body")
                if body is not None:
                    visit(body, [*scope, name], True, [])
            elif target.type == "function_definition":
                name = _text(target.child_by_field_name("name"), src)
                body = target.child_by_field_name("body")
                qual = ".".join([*scope, name])
                first_stmt = body.named_children[0] if body is not None and body.named_children else None
                has_doc = bool(
                    first_stmt is not None
                    and first_stmt.type == "expression_statement"
                    and first_stmt.named_children
                    and first_stmt.named_children[0].type == "string"
                )
                start = (child if child.type == "decorated_definition" else target).start_point[0] + 1
                info = FunctionInfo(
                    file=rel_path, qualname=qual, name=name, start_line=start,
                    end_line=target.end_point[0] + 1, params=_params(target, src), decorators=decos,
                    calls=[], complexity=1, loc=target.end_point[0] - target.start_point[0] + 1,
                    has_docstring=has_doc, is_async=_text(target, src).lstrip().startswith("async"),
                    is_method=in_class, risky_call_score=0.0, bare_excepts=0, broad_excepts=0,
                    raises=0, index_ops=0,
                )
                if body is not None:
                    _analyse_body(body, src, info)
                funcs.append(info)
                if body is not None:
                    visit(body, [*scope, name, "<locals>"], False, [])
            elif child.type in ("block", "if_statement", "try_statement", "with_statement", "else_clause"):
                # module-level conditional definitions (e.g. `if sys.version_info...: def f()`)
                visit(child, scope, in_class, decorators)

    visit(root, [], False, [])
    return ModuleInfo(file=rel_path, imports=imports, functions=funcs, parse_errors=root.has_error)


@dataclass
class CodeMap:
    modules: dict[str, ModuleInfo]
    functions: dict[str, FunctionInfo]  # key -> info
    by_name: dict[str, list[str]]  # simple name -> keys

    def function_source(self, root: Path, key: str) -> str:
        f = self.functions[key]
        lines = (root / f.file).read_text(encoding="utf-8").splitlines()
        return "\n".join(lines[f.start_line - 1 : f.end_line])

    def related(self, key: str, limit: int = 6) -> dict[str, list[str]]:
        """Callers and callees of a function (by simple-name resolution, same-file matches first)."""
        f = self.functions[key]
        callees: list[str] = []
        for name in dict.fromkeys(f.calls):
            cands = self.by_name.get(name, [])
            same = [c for c in cands if c.startswith(f.file + "::")]
            for c in (same or cands)[:1]:
                if c != key:
                    callees.append(c)
        return {"callers": f.callers[:limit], "callees": callees[:limit]}


def build_codemap(root: Path, files: list[str]) -> CodeMap:
    modules: dict[str, ModuleInfo] = {}
    functions: dict[str, FunctionInfo] = {}
    by_name: dict[str, list[str]] = defaultdict(list)
    for rel in files:
        try:
            src = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        mod = parse_module(rel, src)
        modules[rel] = mod
        for fn in mod.functions:
            functions[fn.key] = fn
            by_name[fn.name].append(fn.key)
    # caller index (name based; good enough for ranking and context, cheap on huge repos)
    for key, fn in functions.items():
        for name in set(fn.calls):
            for target in by_name.get(name, []):
                if target != key:
                    functions[target].callers.append(key)
    return CodeMap(modules=modules, functions=functions, by_name=dict(by_name))
