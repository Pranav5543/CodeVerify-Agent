"""The agent: review -> prove with a failing test -> fix -> verify. One target function at a time.

Status rules (the core promise of the product):
  fixed      bug demonstrated by a test that fails on the original code, AND a patch made that test
             pass (stable across reruns) without breaking existing tests or adding lint errors.
  unverified bug demonstrated and the patch makes the proof pass, but no existing test could check for
             regressions.
  proven     bug demonstrated by a failing test, but no patch passed verification.
  suggestion issue looks plausible but could not be demonstrated with a test.
  rejected   the agent's own test showed the code behaves correctly.
"""

from __future__ import annotations

import ast
import logging
import re
from collections.abc import Callable
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from app.agent import prompts
from app.agent.context import TargetContext, TestIndex, build_context
from app.agent.patch import AppliedPatch, PatchError, apply_edits, revert
from app.core.config import Settings
from app.indexer.codemap import CodeMap
from app.indexer.ranker import RankedTarget
from app.indexer.static import lint_file_errors
from app.llm.router import BudgetExceeded, CallMeta, LLMClient
from app.sandbox.base import Sandbox
from app.sandbox.testrunner import TestRun, run_pytest

log = logging.getLogger(__name__)

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
EVIDENCE_TYPES = {"crash", "docstring", "docs", "existing_test", "caller", "language_semantics"}
# tests that fake the platform or external programs check an assumption, not the code
MOCKS_EXTERNAL = re.compile(
    r"monkeypatch\.setattr\(\s*(subprocess|os|sys|platform|shutil|webbrowser)\b"
    r"|setattr\([^)]*[\"'](platform|name|WIN|WINDOWS|MAC|CYGWIN)[\"']"
    r"|patch(\.object)?\(\s*[\"']?(subprocess|os\.|sys\.|platform|shutil|webbrowser)",
)
RAISES_RE = re.compile(r"pytest\.raises\(\s*\(?\s*([A-Za-z_][\w.]*)")
CRASH_RE = re.compile(r"^E\s+(\w+(Error|Exception))\b", re.M)
VALID_CATEGORIES = {"bug", "security", "error_handling", "performance"}
TEST_SIDE_ERRORS = ("ModuleNotFoundError", "ImportError", "SyntaxError", "IndentationError",
                    "fixture '", "AttributeError: module", "NameError: name 'pytest'", "file or directory not found")
TRIVIAL_ASSERT = re.compile(r"^\s*(assert\s+(False|0|None)\b|pytest\.fail\(\s*\)|raise\s+AssertionError\b)", re.M)


class Recorder(Protocol):
    def step(self, target: str, kind: str, summary: str, detail: dict[str, Any] | None = None,
             meta: CallMeta | None = None, finding_id: str | None = None, duration_ms: int = 0) -> None: ...

    def event(self, stage: str, message: str, level: str = "info", data: dict[str, Any] | None = None) -> None: ...


@dataclass
class Baseline:
    available: bool
    run: TestRun | None = None
    duration_s: float = 0.0

    @property
    def passed(self) -> set[str]:
        return self.run.passed if self.run else set()


@dataclass
class FindingResult:
    id: str
    file: str
    symbol: str
    start_line: int
    end_line: int
    category: str
    severity: str
    status: str
    title: str
    description: str
    confidence: float
    risk_score: float
    risk_reasons: list[str]
    proof_test_path: str | None = None
    proof_test_code: str | None = None
    proof_failure_output: str | None = None
    patch_diff: str | None = None
    verification: dict[str, Any] = field(default_factory=dict)
    models_used: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    tokens_used: int = 0
    patched_files: dict[str, str] = field(default_factory=dict)  # not persisted; used by the eval harness


def _clean_issue(raw: dict[str, Any], fn_start: int, fn_end: int) -> dict[str, Any] | None:
    try:
        title = str(raw.get("title", "")).strip()[:300]
        if not title:
            return None
        cat = str(raw.get("category", "bug")).lower()
        sev = str(raw.get("severity", "medium")).lower()
        conf = float(raw.get("confidence", 0.5))
        line = int(raw.get("line", fn_start) or fn_start)
    except (TypeError, ValueError):
        return None
    ev_type = str(raw.get("evidence_type", "")).lower().strip()
    evidence = str(raw.get("evidence", "")).strip()[:1000]
    return {
        "title": title,
        "category": cat if cat in VALID_CATEGORIES else "bug",
        "severity": sev if sev in SEVERITY_ORDER else "medium",
        "line": min(max(line, fn_start), fn_end),
        "trigger": str(raw.get("trigger", ""))[:1000],
        "expected": str(raw.get("expected", ""))[:1000],
        "actual": str(raw.get("actual", ""))[:1000],
        "explanation": str(raw.get("explanation", ""))[:2000],
        "evidence_type": ev_type,
        "evidence": evidence,
        # an issue without evidence for its "expected" behaviour can only ever be a suggestion
        "testable": bool(raw.get("testable", True)) and ev_type in EVIDENCE_TYPES and bool(evidence),
        "confidence": max(0.0, min(1.0, conf)),
    }


def describe(issue: dict[str, Any]) -> str:
    return (f"{issue['title']} (line {issue['line']}, {issue['severity']} {issue['category']})\n"
            f"Trigger: {issue['trigger']}\nExpected: {issue['expected']}\nActual: {issue['actual']}\n"
            f"Explanation: {issue['explanation']}\n"
            f"Evidence ({issue.get('evidence_type') or 'none'}): {issue.get('evidence') or 'none given'}")


class Agent:
    def __init__(self, settings: Settings, llm: LLMClient, sandbox: Sandbox, root: Path, codemap: CodeMap,
                 tests: TestIndex, baseline: Baseline, recorder: Recorder, static_only: bool = False) -> None:
        self.s = settings
        self.llm = llm
        self.sb = sandbox
        self.root = root
        self.cm = codemap
        self.tests = tests
        self.baseline = baseline
        self.rec = recorder
        self.static_only = static_only
        self._cost = 0.0
        self._tokens = 0
        self._models: set[str] = set()
        self._project_text: str | None = None

    def _in_project(self, literal: str) -> bool:
        """Whether a piece of text appears anywhere in the project's code, tests or docs."""
        if self._project_text is None:
            chunks: list[str] = []
            paths = list(self.cm.modules) + list(self.tests.files)
            for pattern in ("*.rst", "*.md", "*.txt"):
                paths += [str(p.relative_to(self.root)) for p in self.root.rglob(pattern)
                          if ".pp-venv" not in p.parts and p.stat().st_size < 500_000][:500]
            for rel in paths:
                try:
                    chunks.append((self.root / rel).read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    continue
            self._project_text = "\n".join(chunks)
        return literal in self._project_text

    # -- bookkeeping ---------------------------------------------------------------------------
    def _llm(self, tier: str, system: str, user: str, purpose: str, target: str, finding_id: str | None) -> dict[str, Any]:
        data, meta = self.llm.complete_json(tier, system, user, purpose)  # type: ignore[arg-type]
        self._cost += meta.cost_usd
        self._tokens += meta.tokens_in + meta.tokens_out
        self._models.add(meta.model)
        self.rec.step(target, purpose, f"{purpose} via {meta.model}" + (" (cached)" if meta.cached else ""),
                      {"response": _truncate_json(data)}, meta=meta, finding_id=finding_id)
        return data

    def _take_usage(self) -> tuple[float, int, list[str]]:
        out = (self._cost, self._tokens, sorted(self._models))
        self._cost, self._tokens, self._models = 0.0, 0, set()
        return out

    # -- main entry ----------------------------------------------------------------------------
    def run_target(self, target: RankedTarget) -> list[FindingResult]:
        key = target.key
        ctx = build_context(self.root, self.cm, key, target.static_issues, self.tests)
        data = self._llm("fast", prompts.REVIEW_SYSTEM, prompts.REVIEW_USER.format(context=ctx.render()),
                         "review", key, None)
        raw_issues = data.get("issues") if isinstance(data.get("issues"), list) else []
        issues = [i for i in (_clean_issue(r, target.fn.start_line, target.fn.end_line) for r in raw_issues if isinstance(r, dict)) if i]
        issues = [i for i in issues if i["confidence"] >= 0.35]
        issues.sort(key=lambda i: (SEVERITY_ORDER[i["severity"]], -i["confidence"]))
        issues = issues[: self.s.max_issues_per_function]
        if not issues:
            self.rec.step(key, "review", "no defects found", {})
            self._take_usage()
            return []
        results: list[FindingResult] = []
        for issue in issues:
            results.append(self._handle_issue(target, ctx, issue))
        return results

    def _base_result(self, target: RankedTarget, issue: dict[str, Any], fid: str, status: str) -> FindingResult:
        return FindingResult(
            id=fid, file=target.fn.file, symbol=target.fn.qualname, start_line=target.fn.start_line,
            end_line=target.fn.end_line, category=issue["category"], severity=issue["severity"], status=status,
            title=issue["title"], description=describe(issue), confidence=issue["confidence"],
            risk_score=target.score, risk_reasons=target.reasons,
        )

    def _handle_issue(self, target: RankedTarget, ctx: TargetContext, issue: dict[str, Any]) -> FindingResult:
        fid = uuid.uuid4().hex
        res = self._base_result(target, issue, fid, "suggestion")
        if self.static_only or not issue["testable"]:
            res.verification = {"reason": "static_only_mode" if self.static_only else "not_testable"}
            self._finish(res)
            return res
        try:
            proof = self._prove(target, ctx, issue, fid)
            if proof["outcome"] == "rejected":
                res.status = "rejected"
                res.verification = {"proof": proof["log"]}
                self._finish(res)
                return res
            if proof["outcome"] != "proven":
                reason = "not_testable" if proof["outcome"] == "not_testable" else "could_not_prove"
                res.verification = {"proof": proof["log"], "reason": reason}
                self._finish(res)
                return res
            res.proof_test_path = proof["path"]
            res.proof_test_code = proof["code"]
            res.proof_failure_output = proof["failure"]
            weak = _proof_weakness(proof["code"], proof["failure"], self.cm.function_source(self.root, target.key),
                                   target.fn.file, issue, self._in_project)
            if weak:
                self.rec.step(target.key, "verify", f"proof too weak to count: {weak}", {}, finding_id=fid)
                res.verification = {"proof": proof["log"], "reason": "weak_proof", "detail": weak}
                self._finish(res)
                return res
            verdict = self._judge(target, ctx, issue, proof, fid)
            if verdict["verdict"] != "real_bug":
                res.status = "rejected" if verdict["verdict"] == "intended_behavior" else "suggestion"
                res.verification = {"proof": proof["log"], "reason": f"judge_{verdict['verdict']}", "detail": verdict["reason"]}
                self._finish(res)
                return res
            res.status = "proven"
            res.verification = {"proof": proof["log"], "judge": verdict}
            fix = self._fix(target, ctx, issue, proof, fid)
            res.verification["fix"] = fix["log"]
            if fix["ok"]:
                res.status = "fixed" if fix["regression"].get("checked") else "unverified"
                res.patch_diff = fix["diff"]
                res.patched_files = fix["files"]
                res.verification["regression"] = fix["regression"]
        except BudgetExceeded:
            self._finish(res)
            raise
        finally:
            self.sb.delete(_proof_rel(self.tests, fid))
        self._finish(res)
        return res

    def _finish(self, res: FindingResult) -> None:
        cost, tokens, models = self._take_usage()
        res.cost_usd, res.tokens_used, res.models_used = cost, tokens, models
        self.rec.event("reviewing", f"{res.status.upper()}: {res.title}", data={"finding_id": res.id, "file": res.file})

    # -- prove ---------------------------------------------------------------------------------
    def _prove(self, target: RankedTarget, ctx: TargetContext, issue: dict[str, Any], fid: str) -> dict[str, Any]:
        rel = _proof_rel(self.tests, fid)
        user = prompts.PROVE_USER.format(issue=describe(issue), context=ctx.render(), test_example=ctx.test_example or "(no tests found)",
                                         test_path=rel)
        log_: list[dict[str, Any]] = []
        followup = ""
        for attempt in range(self.s.max_proof_attempts):
            data = self._llm("strong", prompts.PROVE_SYSTEM, user + followup, "prove", target.key, fid)
            if data.get("not_testable"):
                log_.append({"attempt": attempt, "outcome": "not_testable", "reason": str(data.get("why_it_fails_now", ""))[:500]})
                return {"outcome": "not_testable", "log": log_}
            if data.get("not_a_bug"):
                log_.append({"attempt": attempt, "outcome": "model_withdrew", "reason": str(data.get("why_it_fails_now", ""))[:500]})
                return {"outcome": "rejected", "log": log_}
            code = str(data.get("test_code", ""))
            problem = _lint_test(code, target)
            if problem:
                log_.append({"attempt": attempt, "outcome": "invalid_test", "reason": problem})
                followup = "\n\n" + prompts.PROVE_RETRY.format(outcome="invalid test: " + problem, output="")
                continue
            self.sb.write(rel, code)
            t0 = time.monotonic()
            runs = [run_pytest(self.sb, [rel], self.s.proof_test_timeout_s) for _ in range(2)]
            outcome, detail = _classify_proof(runs, target.fn.file)
            self.rec.step(target.key, "verify", f"proof test run #{attempt + 1}: {outcome}",
                          {"runs": [r.summary() for r in runs], "output": detail[-1500:]}, finding_id=fid,
                          duration_ms=int((time.monotonic() - t0) * 1000))
            log_.append({"attempt": attempt, "outcome": outcome})
            if outcome == "proven":
                return {"outcome": "proven", "path": rel, "code": code, "failure": detail[-4000:], "log": log_}
            followup = "\n\n" + prompts.PROVE_RETRY.format(outcome=outcome, output=detail[-2500:])
        last = log_[-1]["outcome"] if log_ else "none"
        return {"outcome": "rejected" if last == "passed_on_original" and len(log_) > 1 else "inconclusive", "log": log_}

    # -- skeptic -------------------------------------------------------------------------------
    def _judge(self, target: RankedTarget, ctx: TargetContext, issue: dict[str, Any], proof: dict[str, Any], fid: str) -> dict[str, str]:
        """Independent maintainer-style review of a proven bug: real bug, or an assumption baked into the test?"""
        user = prompts.JUDGE_USER.format(issue=describe(issue), context=ctx.render(), test_path=proof["path"],
                                         test_code=proof["code"], failure=proof["failure"][-2500:])
        data = self._llm("strong", prompts.JUDGE_SYSTEM, user, "judge", target.key, fid)
        verdict = str(data.get("verdict", "")).strip().lower()
        if verdict not in {"real_bug", "intended_behavior", "invented_requirement", "test_problem"}:
            verdict = "test_problem"  # unparseable verdicts never let a finding through
        result = {"verdict": verdict, "reason": str(data.get("reason", ""))[:1000]}
        self.rec.step(target.key, "verify", f"skeptic verdict: {verdict}", result, finding_id=fid)
        return result

    # -- fix -----------------------------------------------------------------------------------
    def _fix(self, target: RankedTarget, ctx: TargetContext, issue: dict[str, Any], proof: dict[str, Any], fid: str) -> dict[str, Any]:
        allowed = {target.fn.file} | {self.cm.functions[k].file for k in self.cm.related(target.key)["callees"] if k in self.cm.functions}
        user = prompts.FIX_USER.format(issue=describe(issue), context=ctx.render(include_file=True),
                                       test_path=proof["path"], test_code=proof["code"], failure=proof["failure"][-2500:])
        log_: list[dict[str, Any]] = []
        followup = ""
        for attempt in range(self.s.max_fix_attempts):
            data = self._llm("strong", prompts.FIX_SYSTEM, user + followup, "fix", target.key, fid)
            patch: AppliedPatch | None = None
            try:
                edits = data.get("edits") if isinstance(data.get("edits"), list) else []
                lint_before = {r: lint_file_errors(self.root, r) for r in allowed}
                patch = apply_edits(self.root, edits, allowed)
                ok, reason, details, regression = self._verify(patch, proof["path"], lint_before, target.key, fid)
                log_.append({"attempt": attempt, "ok": ok, "reason": reason, "changed_lines": patch.changed_lines()})
                if ok:
                    diff = patch.diff()
                    files = dict(patch.updated)
                    revert(self.root, patch)
                    return {"ok": True, "diff": diff, "files": files, "log": log_, "regression": regression}
                followup = "\n\n" + prompts.FIX_RETRY.format(reason=reason, details=details[-2500:])
            except PatchError as e:
                log_.append({"attempt": attempt, "ok": False, "reason": f"patch_error: {e}"})
                self.rec.step(target.key, "verify", f"patch rejected: {e}", {}, finding_id=fid)
                followup = "\n\n" + prompts.FIX_RETRY.format(reason=f"could not apply edits: {e}", details="")
            finally:
                revert(self.root, patch)
        return {"ok": False, "log": log_}

    def _verify(self, patch: AppliedPatch, proof_rel: str, lint_before: dict[str, list[str]], key: str,
                fid: str) -> tuple[bool, str, str, dict[str, Any]]:
        t0 = time.monotonic()
        # 1. no new syntax / undefined-name errors
        for rel in patch.updated:
            new_errs = set(lint_file_errors(self.root, rel)) - set(lint_before.get(rel, []))
            if new_errs:
                self.rec.step(key, "verify", "fix rejected: introduces lint errors", {"errors": sorted(new_errs)}, finding_id=fid)
                return False, "the patch introduces errors", "\n".join(sorted(new_errs)), {}
        # 2. proof test passes, every time
        for i in range(self.s.flaky_reruns):
            run = run_pytest(self.sb, [proof_rel], self.s.proof_test_timeout_s)
            if not run.all_passed:
                self.rec.step(key, "verify", f"fix rejected: proof test still fails (run {i + 1})",
                              {"run": run.summary(), "output": run.exec.tail(1500)}, finding_id=fid)
                return False, "the proof test still fails with this patch", _failure_text(run), {}
        # 3. no regressions in related (or all) existing tests
        regression = self._regression_check(patch, key)
        if regression["new_failures"]:
            self.rec.step(key, "verify", f"fix rejected: breaks {len(regression['new_failures'])} existing test(s)",
                          regression, finding_id=fid)
            return False, "the patch breaks existing tests", "\n".join(regression["new_failures"][:10]) + "\n" + regression.get("output", ""), regression
        summary = ("fix verified: proof test passes, no regressions, lint clean" if regression["checked"] else
                   f"proof test passes, but regressions were not checked: {regression.get('reason', 'unknown')}")
        self.rec.step(key, "verify", summary,
                      {"regression": {k: v for k, v in regression.items() if k != "output"}}, finding_id=fid,
                      duration_ms=int((time.monotonic() - t0) * 1000))
        return True, "ok", "", {k: v for k, v in regression.items() if k != "output"}

    def _regression_check(self, patch: AppliedPatch, key: str) -> dict[str, Any]:
        if not self.baseline.available or not self.baseline.run:
            return {"checked": False, "reason": "no working test suite", "new_failures": []}
        related: list[str] = []
        for rel in patch.updated:
            related += self.tests.related(rel, self.cm.functions[key].qualname, limit=8)
        related = sorted(set(related))
        scope = "related"
        if not related:
            if self.baseline.duration_s > self.s.test_timeout_s * 0.6:
                return {"checked": False, "reason": "no related tests and full suite too slow", "new_failures": []}
            related, scope = [], "full_suite"
        run = run_pytest(self.sb, related or None, self.s.test_timeout_s)
        if not run.parsed:
            return {"checked": True, "scope": scope, "new_failures": ["<test run crashed>"], "output": run.exec.tail(2000)}
        broken = sorted(t for t in (set(run.failed) | set(run.errors)) if t in self.baseline.passed)
        if not broken and not (run.passed & self.baseline.passed):
            return {"checked": False, "reason": "no previously passing test was run", "new_failures": []}
        return {"checked": True, "scope": scope, "files": related[:20], "ran": run.collected,
                "new_failures": broken, "output": _failure_text(run)}


# -- helpers -------------------------------------------------------------------------------------
def _proof_rel(tests: TestIndex, fid: str) -> str:
    return f"{tests.test_dir()}/test_pp_{fid[:10]}.py"


def _lint_test(code: str, target: RankedTarget) -> str | None:
    if not code.strip():
        return "empty test"
    if "def test" not in code:
        return "no test function defined"
    if TRIVIAL_ASSERT.search(code):
        return "uses an assertion that can never pass"
    names = {target.fn.name, *target.fn.qualname.split(".")}
    if not any(re.search(rf"\b{re.escape(n)}\b", code) for n in names if n and n != "<locals>"):
        return f"test never references {target.fn.qualname}"
    try:
        compile(code, "test", "exec")
    except SyntaxError as e:
        return f"syntax error: {e}"
    return None


def invented_literals(test_code: str) -> list[str]:
    """String literals (12+ chars) the test's asserts expect, that the test itself didn't supply as input."""
    try:
        tree = ast.parse(test_code)
    except SyntaxError:
        return []
    in_asserts: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            for sub in ast.walk(node.test):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and len(sub.value.strip()) >= 12:
                    in_asserts.add(sub.value)
    supplied: list[str] = []
    stack: list[ast.AST] = [tree]
    while stack:  # every string constant outside assert statements = input the test supplied itself
        node = stack.pop()
        if isinstance(node, ast.Assert):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # docstrings and bare strings describe the expectation, they don't supply input
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            supplied.append(node.value)
        stack.extend(ast.iter_child_nodes(node))
    return sorted(lit for lit in in_asserts if not any(lit in x or (len(x) >= 8 and x in lit) for x in supplied))


def _proof_weakness(test_code: str, failure: str, fn_source: str, target_file: str, issue: dict[str, Any],
                    in_project: Callable[[str], bool] | None = None) -> str | None:
    """Reasons a failing test does not really demonstrate a bug. None = the proof counts."""
    crash = CRASH_RE.search(failure)
    is_crash = bool(crash) and crash.group(1) not in ("AssertionError", "Failed") and target_file in failure
    if not is_crash and in_project is not None:
        evidence = str(issue.get("evidence", ""))
        for lit in invented_literals(test_code):
            if lit not in evidence and not in_project(lit):
                return f"the test expects text that appears nowhere in the project ({lit[:60]!r}), so the expectation was invented"
    if MOCKS_EXTERNAL.search(test_code) and not is_crash:
        return "the test fakes the platform or external programs, so it checks an assumption about them, not the code"
    if "DID NOT RAISE" in failure:
        expected = [n.rsplit(".", 1)[-1] for n in RAISES_RE.findall(test_code)]
        promised = issue.get("evidence_type") in ("docstring", "docs", "existing_test")
        if expected and not promised and not any(re.search(rf"\b{re.escape(n)}\b", fn_source) for n in expected):
            return f"the test demands {', '.join(expected)}, which the function never raises or documents"
    return None


def _failure_text(run: TestRun) -> str:
    parts = [f"{tid}\n{txt}" for tid, txt in list(run.failed.items())[:5] + list(run.errors.items())[:5]]
    return ("\n\n".join(parts) or run.exec.tail(3000))[-6000:]


def _classify_proof(runs: list[TestRun], target_file: str) -> tuple[str, str]:
    first = runs[0]
    detail = _failure_text(first)
    if not all(r.parsed for r in runs) or first.collected == 0:
        return "test_error", first.exec.tail(3000)
    if first.errors:
        return "test_error", detail
    if all(r.all_passed for r in runs):
        return "passed_on_original", "the test passed on the current code, so it does not demonstrate the bug"
    if not all(r.failed for r in runs):
        return "flaky", "the test result was not stable across runs"
    text = "\n".join(first.failed.values())
    if any(m in text for m in TEST_SIDE_ERRORS):
        return "test_error", detail
    # the failure must come from an assertion or from the code under test, not the test's own plumbing
    stem = Path(target_file).stem
    if "assert" in text.lower() or "DID NOT RAISE" in text or target_file in text or f"{stem}.py" in text:
        return "proven", detail
    return "test_error", detail


def _truncate_json(data: dict[str, Any], limit: int = 6000) -> dict[str, Any]:
    import json

    s = json.dumps(data)
    return data if len(s) <= limit else {"truncated": s[:limit]}
