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
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from textwrap import dedent as textwrap_dedent
from typing import Any, Protocol

from app.agent import prompts
from app.agent.context import TargetContext, TestIndex, build_context
from app.agent.patch import AppliedPatch, PatchError, apply_edits, revert
from app.core.config import Settings
from app.indexer.codemap import CodeMap
from app.indexer.ranker import RankedTarget
from app.indexer.static import lint_file_errors
from app.llm.router import BudgetExceeded, CallMeta, LLMBadOutput, LLMClient
from app.sandbox.base import Sandbox
from app.sandbox.testrunner import TestRun, coverage_lines, run_pytest

log = logging.getLogger(__name__)

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
EVIDENCE_TYPES = {"crash", "docstring", "docs", "existing_test", "caller", "language_semantics", "issue_report"}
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
        self.extra_text = ""  # e.g. the GitHub issue in issue mode: text the proof may legitimately quote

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
        return literal in self._project_text or (bool(self.extra_text) and literal in self.extra_text)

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

    def run_issue(self, target: RankedTarget, issue_text: str, issue_url: str) -> FindingResult | None:
        """Issue mode: the bug comes from a GitHub issue. Returns None if this function is not where it lives."""
        key = target.key
        ctx = build_context(self.root, self.cm, key, target.static_issues, self.tests)
        data = self._llm("strong", prompts.ISSUE_SYSTEM,
                         prompts.ISSUE_USER.format(issue=issue_text, context=ctx.render()), "read_issue", key, None)
        if not data.get("relevant"):
            self.rec.step(key, "review", "the issue is not about this function", {})
            self._take_usage()
            return None
        issue = _clean_issue({**data, "evidence_type": "issue_report", "evidence": issue_url, "testable": True},
                             target.fn.start_line, target.fn.end_line)
        if issue is None:
            self._take_usage()
            return None
        issue["evidence"] = f"GitHub issue {issue_url}:\n{issue_text[:3000]}"
        issue["confidence"] = max(issue["confidence"], 0.6)
        self.extra_text = issue_text
        return self._handle_issue(target, ctx, issue)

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
            proof, verdict = self._prove_and_judge(target, ctx, issue, fid)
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
            if verdict["verdict"] == "weak_proof":
                res.verification = {"proof": proof["log"], "reason": "weak_proof", "detail": verdict["reason"]}
                self._finish(res)
                return res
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
        except LLMBadOutput as e:
            # keep whatever was already established (e.g. a proven bug whose fix step got a bad answer)
            res.verification = {**(res.verification or {}), "reason": "model_gave_no_usable_answer", "detail": str(e)[:300]}
        finally:
            self.sb.delete(_proof_rel(self.tests, fid))
        self._finish(res)
        return res

    def _finish(self, res: FindingResult) -> None:
        cost, tokens, models = self._take_usage()
        res.cost_usd, res.tokens_used, res.models_used = cost, tokens, models
        self.rec.event("reviewing", f"{res.status.upper()}: {res.title}", data={"finding_id": res.id, "file": res.file})

    # -- prove ---------------------------------------------------------------------------------
    def _prove_and_judge(self, target: RankedTarget, ctx: TargetContext, issue: dict[str, Any],
                         fid: str) -> tuple[dict[str, Any], dict[str, str]]:
        """Prove the bug, then let the skeptic review the proof.

        When the skeptic finds the *test itself* is broken (it fails for a reason unrelated to the bug, e.g. a
        missing setup step), the agent gets one more try with that review, as a developer would fix their test.
        A verdict about the bug itself (intended behaviour, invented requirement) is final.
        """
        feedback = ""
        verdict: dict[str, str] = {"verdict": "none", "reason": ""}
        proof: dict[str, Any] = {"outcome": "none", "log": []}
        for round_ in range(1 + self.s.proof_review_retries):
            proof = self._prove(target, ctx, issue, fid, feedback)
            if proof["outcome"] != "proven":
                return proof, verdict
            weak = _proof_weakness(proof["code"], proof["failure"], self.cm.function_source(self.root, target.key),
                                   target.fn.file, issue, self._in_project)
            if weak:
                self.rec.step(target.key, "verify", f"proof too weak to count: {weak}", {}, finding_id=fid)
                verdict = {"verdict": "weak_proof", "reason": weak}
            else:
                verdict = self._judge(target, ctx, issue, proof, fid)
            if verdict["verdict"] not in ("test_problem", "weak_proof") or round_ == self.s.proof_review_retries:
                return proof, verdict
            self.rec.step(target.key, "verify", "rewriting the proof test after the review", {}, finding_id=fid)
            feedback = "\n\n" + prompts.PROVE_REVIEW_RETRY.format(test_code=proof["code"][:4000],
                                                                    failure=proof["failure"][-2000:],
                                                                    review=verdict["reason"][:1500])
        return proof, verdict

    def _prove(self, target: RankedTarget, ctx: TargetContext, issue: dict[str, Any], fid: str,
               feedback: str = "") -> dict[str, Any]:
        rel = _proof_rel(self.tests, fid)
        user = prompts.PROVE_USER.format(issue=describe(issue), context=ctx.render(), test_example=ctx.test_example or "(no tests found)",
                                         test_path=rel)
        log_: list[dict[str, Any]] = []
        followup = feedback
        for attempt in range(self.s.max_proof_attempts):
            data = self._llm("strong", prompts.PROVE_SYSTEM, user + followup, "prove", target.key, fid)
            if data.get("not_testable"):
                why = str(data.get("why_it_fails_now", ""))[:500]
                log_.append({"attempt": attempt, "outcome": "not_testable", "reason": why})
                self.rec.step(target.key, "verify", f"model says this cannot be tested: {why[:200]}", {}, finding_id=fid)
                return {"outcome": "not_testable", "log": log_}
            if data.get("not_a_bug"):
                why = str(data.get("why_it_fails_now", ""))[:500]
                log_.append({"attempt": attempt, "outcome": "model_withdrew", "reason": why})
                self.rec.step(target.key, "verify", f"model withdrew the bug: {why[:200]}", {}, finding_id=fid)
                return {"outcome": "rejected", "log": log_}
            code = str(data.get("test_code", ""))
            problem = _lint_test(code, target, self.cm, runtime_check=True)
            if problem:
                log_.append({"attempt": attempt, "outcome": "invalid_test", "reason": problem})
                self.rec.step(target.key, "verify", f"proof test #{attempt + 1} rejected before running: {problem}",
                              {"test_code": code[:3000]}, finding_id=fid)
                followup = "\n\n" + prompts.PROVE_RETRY.format(outcome="invalid test: " + problem, output="")
                continue
            indirect = not _references(code, _target_names(target))
            self.sb.write(rel, code)
            t0 = time.monotonic()
            runs = [run_pytest(self.sb, [rel], self.s.proof_test_timeout_s, coverage=indirect and i == 0)
                    for i in range(2)]
            outcome, detail = _classify_proof(runs, target.fn.file)
            if indirect and outcome == "proven":
                ran = _target_ran(coverage_lines(self.sb), target,
                                  _body_start(self.cm.function_source(self.root, target.key), target.fn.start_line))
                reachable_by_name = _references(code, _neighbour_names(self.cm, target))
                if ran is False or (ran is None and not reachable_by_name):
                    outcome = "missed_target"
                    detail = (f"the test failed, but {target.fn.qualname} "
                              + ("never ran during it" if ran is False else "could not be shown to run during it")
                              + f", so the failure may come from somewhere else. Call code that reaches "
                              f"{target.fn.qualname}.\n\n" + detail)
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


def _references(code: str, names: set[str]) -> bool:
    return any(re.search(rf"\b{re.escape(n)}\b", code) for n in names if n and n != "<locals>")


def _target_names(target: RankedTarget) -> set[str]:
    return {target.fn.name, *target.fn.qualname.split(".")}


def _neighbour_names(cm: CodeMap | None, target: RankedTarget) -> set[str]:
    """Public names that lead to the target: the module itself and the public functions/classes of its file."""
    file = target.fn.file
    stem = Path(file).stem
    names = {stem} if stem != "__init__" else {Path(file).parent.name}
    if cm is not None:
        for fn in cm.functions.values():
            if fn.file == file:
                top = fn.qualname.split(".")[0]
                if not top.startswith("_") and top != "<locals>":
                    names.add(top)
    return names


def _lint_test(code: str, target: RankedTarget, cm: CodeMap | None = None, runtime_check: bool = False) -> str | None:
    if not code.strip():
        return "empty test"
    if "def test" not in code:
        return "no test function defined"
    if TRIVIAL_ASSERT.search(code):
        return "uses an assertion that can never pass"
    # Bugs are usually reached through public API that may live in another file (Validator -> format
    # checker, Executor -> evaluate_call). With a run-time check, any entry point is fine: the test must then
    # show that the target's body really executed. Without one, fall back to a name-based guess.
    if not runtime_check and not _references(code, _target_names(target)) \
            and not _references(code, _neighbour_names(cm, target)):
        return f"test never references {target.fn.qualname} or the code that calls it"
    try:
        compile(code, "test", "exec")
    except SyntaxError as e:
        return f"syntax error: {e}"
    return None


def _body_start(fn_source: str, start_line: int) -> int:
    """First line of the function's body. The ``def`` line, decorators and default values run at import time,
    so only body lines show that the function was actually called."""
    try:
        tree = ast.parse(textwrap_dedent(fn_source))
    except SyntaxError:
        return start_line + 1
    fn = next((n for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)), None)
    if fn is None or not fn.body:
        return start_line + 1
    body = fn.body
    if len(body) > 1 and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
        body = body[1:]  # skip the docstring
    return start_line + body[0].lineno - 1


def _target_ran(cov: dict[str, set[int]] | None, target: RankedTarget, body_start: int | None = None) -> bool | None:
    """Did a line of the target function's body execute? None = coverage unavailable, so it cannot be checked."""
    if not cov:
        return None
    first = body_start if body_start is not None else target.fn.start_line + 1
    file = target.fn.file
    tail = file.split("src/", 1)[1] if file.startswith("src/") else file
    lines = cov.get(file)
    if lines is None:  # installed copy (site-packages/pkg/mod.py)
        hits = [v for k, v in cov.items() if k.endswith("/" + tail) or k == tail]
        lines = hits[0] if hits else set()
    return any(first <= n <= target.fn.end_line for n in lines)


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
