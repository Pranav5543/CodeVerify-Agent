"""Scan pipeline: clone -> set up env -> baseline tests -> index -> rank -> agent review -> results.

Each stage is a separate function so the eval harness can reuse them.
"""

from __future__ import annotations

import logging
import shutil
import time
import traceback
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.agent import prompts
from app.agent.context import TestIndex
from app.agent.issue import IssueError, fetch_issue, locate_functions, parse_issue_url
from app.agent.loop import Agent, Baseline, FindingResult
from app.agent.trace import trace_issue
from app.core.config import Settings, get_settings
from app.db.models import AgentStep, EvalRun, Finding, Repo, Scan, ScanEvent, ScanStatus, utcnow
from app.db.session import session_scope
from app.indexer.churn import compute_churn
from app.indexer.codemap import CodeMap, build_codemap
from app.indexer.ranker import RankedTarget, rank_functions
from app.indexer.repo import Inventory, checkout, clone_repo, discover_files, repo_slug
from app.indexer.static import StaticIssue, run_static
from app.llm.router import (
    Budget,
    BudgetExceeded,
    CallMeta,
    LLMBadOutput,
    LLMCancelled,
    LLMClient,
    LLMRouter,
    LLMUnavailable,
)
from app.sandbox.base import Sandbox
from app.sandbox.envsetup import install_packages, missing_packages, setup_environment
from app.sandbox.factory import make_sandbox
from app.sandbox.testrunner import coverage_lines, run_pytest

log = logging.getLogger(__name__)

LLMFactory = Callable[[Budget, Callable[[str, CallMeta], None]], LLMClient]


class ScanCancelled(Exception):
    pass


# --------------------------------------------------------------------------------------------- recorder
class DbRecorder:
    """Persists progress events and agent steps so the dashboard can stream them."""

    def __init__(self, scan_id: str) -> None:
        self.scan_id = scan_id
        self._seq = 0

    def event(self, stage: str, message: str, level: str = "info", data: dict[str, Any] | None = None) -> None:
        log.info("[%s] %s: %s", self.scan_id[:8], stage, message)
        with session_scope() as db:
            db.add(ScanEvent(scan_id=self.scan_id, stage=stage, message=message[:2000], level=level, data=data or {}))

    def step(self, target: str, kind: str, summary: str, detail: dict[str, Any] | None = None,
             meta: CallMeta | None = None, finding_id: str | None = None, duration_ms: int = 0) -> None:
        self._seq += 1
        with session_scope() as db:
            db.add(AgentStep(
                scan_id=self.scan_id, finding_id=finding_id, target=target[:500], seq=self._seq, kind=kind,
                summary=summary[:2000], detail=detail or {}, model=meta.model if meta else None,
                tokens_in=meta.tokens_in if meta else 0, tokens_out=meta.tokens_out if meta else 0,
                cost_usd=meta.cost_usd if meta else 0.0, duration_ms=(meta.duration_ms if meta else duration_ms),
            ))


def _set_status(scan_id: str, status: ScanStatus, **fields: Any) -> None:
    with session_scope() as db:
        scan = db.get(Scan, scan_id)
        assert scan is not None
        if scan.status == ScanStatus.cancelled.value and status != ScanStatus.cancelled:
            raise ScanCancelled()
        scan.status = status.value
        for k, v in fields.items():
            setattr(scan, k, v)


def _is_cancelled(scan_id: str) -> bool:
    with session_scope() as db:
        scan = db.get(Scan, scan_id)
        return scan is None or scan.status == ScanStatus.cancelled.value


def _check_cancelled(scan_id: str) -> None:
    with session_scope() as db:
        scan = db.get(Scan, scan_id)
        if scan is None or scan.status == ScanStatus.cancelled.value:
            raise ScanCancelled()


# --------------------------------------------------------------------------------------------- stages
@dataclass
class Prepared:
    clone_dir: Path
    workspace: Path
    commit_sha: str
    inventory: Inventory


def prepare_repo(s: Settings, url: str, ref: str | None, workspace: Path, target_paths: list[str] | None = None) -> Prepared:
    clone_dir = s.clones_dir / repo_slug(url)
    if (clone_dir / ".git").exists():
        try:
            import subprocess

            subprocess.run(["git", "fetch", "--quiet", "--filter=blob:none", "origin"], cwd=clone_dir,
                           capture_output=True, timeout=600, check=True)
            checkout(clone_dir, ref or "origin/HEAD")
        except Exception:
            clone_repo(url, clone_dir, ref)
    else:
        clone_repo(url, clone_dir, ref)
    import subprocess

    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=clone_dir, capture_output=True, text=True).stdout.strip()
    if workspace.exists():
        shutil.rmtree(workspace)
    shutil.copytree(clone_dir, workspace, ignore=shutil.ignore_patterns(".git"), symlinks=True)
    if s.sandbox_backend == "docker":
        _chown_tree(workspace, 1000, 1000)
    inv = discover_files(workspace, s.max_file_bytes, s.max_repo_files, target_paths)
    return Prepared(clone_dir, workspace, sha, inv)


def _chown_tree(path: Path, uid: int, gid: int) -> None:
    import os

    for dirpath, dirnames, filenames in os.walk(path):
        for name in dirnames + filenames:
            try:
                os.lchown(os.path.join(dirpath, name), uid, gid)
            except PermissionError:
                return
    try:
        os.lchown(path, uid, gid)
    except PermissionError:
        pass


@dataclass
class EnvState:
    static_only: bool
    baseline: Baseline
    coverage: dict[str, set[int]] | None
    info: dict[str, Any] = field(default_factory=dict)


def setup_and_baseline(s: Settings, sb: Sandbox, prep: Prepared, rec: DbRecorder | Any, want_coverage: bool = True) -> EnvState:
    info: dict[str, Any] = {}
    setup = setup_environment(sb, prep.workspace, s.setup_timeout_s)
    info["setup"] = {"ok": setup.ok, "strategy": setup.strategy, "duration_s": round(setup.duration_s, 1)}
    if not setup.ok:
        rec.event("setting_up", "Could not install the project's dependencies; continuing in static-only mode",
                  level="warning", data={"log": setup.log_tail[-2000:]})
        return EnvState(True, Baseline(False), None, info)
    rec.event("setting_up", f"Environment ready in {setup.duration_s:.0f}s")
    if not prep.inventory.test_files:
        rec.event("setting_up", "Repository has no test files; proofs will still run, regressions cannot be checked", level="warning")
        return EnvState(False, Baseline(False), None, info)
    t0 = time.monotonic()
    run = run_pytest(sb, None, s.test_timeout_s, coverage=want_coverage)
    # Test dependencies the repo forgot to declare (or that we could not detect): install what the
    # import errors name and run again, at most twice.
    installed: list[str] = []
    for _ in range(2):
        if run.parsed and not run.errors:
            break
        text = run.exec.tail(20000) + "\n".join(run.errors.values())
        pkgs = [p for p in missing_packages(text) if p not in installed]
        if not pkgs or not install_packages(sb, pkgs):
            break
        installed += pkgs
        rec.event("setting_up", f"Installed missing test dependencies: {', '.join(pkgs)}")
        t0 = time.monotonic()
        run = run_pytest(sb, None, s.test_timeout_s, coverage=want_coverage)
    if installed:
        info["installed_missing"] = installed
    dur = time.monotonic() - t0
    cov = coverage_lines(sb) if want_coverage and run.parsed else None
    info["baseline"] = {**run.summary(), "duration_s": round(dur, 1), "parsed": run.parsed}
    if not run.parsed or run.collected == 0:
        rec.event("setting_up", "Existing test suite could not run; regression checks disabled", level="warning",
                  data={"output": run.exec.tail(1500)})
        return EnvState(False, Baseline(False), None, info)
    rec.event("setting_up", f"Baseline: {len(run.passed)} passed, {len(run.failed)} failed, "
                            f"{len(run.errors)} errors in {dur:.0f}s", data=info["baseline"])
    return EnvState(False, Baseline(True, run, dur), cov, info)


@dataclass
class Indexed:
    codemap: CodeMap
    static: list[StaticIssue]
    ranked: list[RankedTarget]
    tests: TestIndex


def index_and_rank(prep: Prepared, coverage: dict[str, set[int]] | None, limit: int, only_keys: set[str] | None = None) -> Indexed:
    src = [f.path for f in prep.inventory.source_files]
    cm = build_codemap(prep.workspace, src)
    static = run_static(prep.workspace, src)
    churn = compute_churn(prep.clone_dir)
    ranked = rank_functions(cm, static, churn, coverage, limit=10**9 if only_keys else limit)
    if only_keys is not None:
        ranked = [r for r in ranked if r.key in only_keys][:limit]
    tests = TestIndex(prep.workspace, [f.path for f in prep.inventory.test_files])
    return Indexed(cm, static, ranked, tests)


def pick_issue_targets(prep: Prepared, idx: Indexed, env: EnvState, issue: Any, llm: LLMClient, rec: Any,
                       limit: int = 3, sb: Sandbox | None = None) -> list[RankedTarget]:
    """Issue mode: find the functions the issue is about.

    1. Run the issue's own example in the sandbox and record which repository functions executed.
       If that works, the model picks from the functions that actually ran (named ones are marked).
    2. Otherwise fall back to functions named in the issue, then to the model picking from the code map.
    """
    named = locate_functions(idx.codemap, issue.text(), limit=10)
    named_reason = {k: r for k, _, r in named}
    keys: list[str] = []
    reasons: dict[str, str] = {}

    trace = None
    if sb is not None and not env.static_only:
        try:
            trace = trace_issue(sb, idx.codemap, issue.text())
        except Exception:  # noqa: BLE001 - locating must never fail the scan
            log.exception("tracing the issue example failed")
            trace = None
    executed = {k: n for k, n in (trace.executed if trace else {}).items()
                if not idx.codemap.functions[k].file.startswith(("tests/", "test/"))}
    if trace and trace.ran:
        rec.event("ranking", f"Ran the issue's example: {len(executed)} repository functions executed"
                             + (f"; it raised {trace.error.splitlines()[-1][:120]}" if trace.error else ""),
                  data={"executed": dict(sorted(executed.items(), key=lambda kv: -kv[1])[:40])})
    if executed:
        order = sorted(executed, key=lambda k: (k not in named_reason, -executed[k]))[:150]
        listing = "\n".join(f"{k}  (ran {executed[k]}x" + (f"; {named_reason[k]}" if k in named_reason else "") + ")"
                             for k in order)
        try:
            data, _ = llm.complete_json("fast", prompts.PICK_TRACE_SYSTEM,
                                        prompts.PICK_TRACE_USER.format(issue=issue.text(3000),
                                                                       error=(trace.error if trace else None) or "none",
                                                                       executed=listing), "locate_issue")
            keys = [k for k in (data.get("keys") or []) if isinstance(k, str) and k in executed][:limit]
        except (LLMBadOutput, LLMUnavailable):
            keys = []
        if not keys:  # model unavailable: named functions that ran, then the most-called ones
            keys = [k for k in order if k in named_reason][:limit] or order[:limit]
        for k in keys:
            reasons[k] = f"ran when reproducing the issue ({executed[k]} calls)" + (
                f"; {named_reason[k]}" if k in named_reason else "")
    if not keys:
        keys = [k for k, _, _ in named][:limit]
        reasons = dict(named_reason)
    if not keys:
        listing = sorted(idx.codemap.functions)[:600]
        try:
            data, _ = llm.complete_json("fast", prompts.PICK_SYSTEM,
                                        prompts.PICK_USER.format(issue=issue.text(3000), keys="\n".join(listing)),
                                        "locate_issue")
            keys = [k for k in (data.get("keys") or []) if isinstance(k, str) and k in idx.codemap.functions][:limit]
            reasons = {k: "picked by the model from the repository's code map" for k in keys}
        except (LLMBadOutput, LLMUnavailable):
            keys = []
    if not keys:
        return []
    ranked = rank_functions(idx.codemap, idx.static, compute_churn(prep.clone_dir), env.coverage, limit=10**9)
    by_key = {r.key: r for r in ranked}
    out: list[RankedTarget] = []
    for k in keys:
        r = by_key.get(k) or RankedTarget(key=k, fn=idx.codemap.functions[k], score=0.0)
        r.reasons = [reasons.get(k, "named in the issue"), *r.reasons]
        out.append(r)
    rec.event("ranking", f"The issue points to: {', '.join(k.split('::')[-1] for k in keys)}")
    return out


def save_finding(scan_id: str, f: FindingResult) -> None:
    with session_scope() as db:
        db.add(Finding(
            id=f.id, scan_id=scan_id, file=f.file, symbol=f.symbol, start_line=f.start_line, end_line=f.end_line,
            category=f.category, severity=f.severity, status=f.status, title=f.title, description=f.description,
            confidence=f.confidence, risk_score=f.risk_score, risk_reasons=f.risk_reasons,
            proof_test_path=f.proof_test_path, proof_test_code=f.proof_test_code,
            proof_failure_output=f.proof_failure_output, patch_diff=f.patch_diff, verification=f.verification,
            models_used=f.models_used, cost_usd=f.cost_usd, tokens_used=f.tokens_used,
        ))


def default_llm_factory(s: Settings) -> LLMFactory:
    def make(budget: Budget, on_call: Callable[[str, CallMeta], None]) -> LLMClient:
        return LLMRouter(s, budget, on_call)

    return make


# --------------------------------------------------------------------------------------------- scan
def run_scan(scan_id: str, llm_factory: LLMFactory | None = None, settings: Settings | None = None) -> None:
    s = settings or get_settings()
    rec = DbRecorder(scan_id)
    workspace = s.workspaces_dir / scan_id
    sb: Sandbox | None = None
    t_start = time.monotonic()
    stats: dict[str, Any] = {}
    try:
        with session_scope() as db:
            scan = db.get(Scan, scan_id)
            if scan is None:
                return
            if scan.status != ScanStatus.queued.value:
                log.info("scan %s already %s, skipping", scan_id, scan.status)
                return
            repo = db.get(Repo, scan.repo_id)
            assert repo is not None
            url, ref, mode = repo.url, scan.ref, scan.mode
            max_fn, token_budget, usd_budget = scan.max_functions, scan.token_budget, scan.budget_usd
            target_paths = list(scan.target_paths or [])
            issue_url = ((scan.stats or {}).get("issue") or {}).get("url")
        if llm_factory is None and mode != "static_only":
            LLMRouter(s, Budget(token_limit=1)).models("fast")  # fail fast if no provider key is configured
        issue = None
        if mode == "issue":
            issue = parse_issue_url(issue_url or "")
            if issue is None:
                raise RuntimeError("Issue scan without a valid issue link")
            try:
                fetch_issue(issue)
            except IssueError as e:
                raise RuntimeError(str(e)) from e
            stats["issue"] = {**issue.to_dict(), "comments": len(issue.comments)}
            rec.event("queued", f"Read issue #{issue.number}: {issue.title}",
                      data={"issue": issue.to_dict()})
        _set_status(scan_id, ScanStatus.cloning, started_at=utcnow(), stats=stats)
        rec.event("cloning", f"Cloning {url}" + (f" at {ref}" if ref else ""))
        prep = prepare_repo(s, url, ref, workspace, target_paths)
        inv = prep.inventory
        stats["files"] = {"python_files": inv.total_py_files, "source": len(inv.source_files),
                          "tests": len(inv.test_files), "skipped": inv.skipped}
        _set_status(scan_id, ScanStatus.setting_up, commit_sha=prep.commit_sha, stats=stats)
        rec.event("cloning", f"Commit {prep.commit_sha[:10]}: {len(inv.source_files)} source files, "
                             f"{len(inv.test_files)} test files ({sum(inv.skipped.values())} skipped)")
        if not inv.source_files:
            raise RuntimeError("No Python source files found in this repository")

        sb = make_sandbox(s, workspace)
        if mode == "static_only":
            env = EnvState(True, Baseline(False), None, {"setup": {"skipped": True}})
        else:
            env = setup_and_baseline(s, sb, prep, rec)
        stats["environment"] = env.info
        _check_cancelled(scan_id)

        _set_status(scan_id, ScanStatus.indexing, stats=stats)
        if issue is not None:
            idx = index_and_rank(prep, env.coverage, max_fn, only_keys=set())  # codemap only, targets below
        else:
            idx = index_and_rank(prep, env.coverage, max_fn)
        stats["index"] = {"functions": len(idx.codemap.functions), "static_issues": len(idx.static),
                          "static_by_tool": dict(Counter(i.tool for i in idx.static))}
        rec.event("indexing", f"Mapped {len(idx.codemap.functions)} functions; static checkers flagged {len(idx.static)} issues")
        _set_status(scan_id, ScanStatus.ranking, stats=stats)
        budget = Budget(token_limit=token_budget, usd_limit=usd_budget)

        def on_call(purpose: str, meta: CallMeta) -> None:
            with session_scope() as db:
                sc = db.get(Scan, scan_id)
                if sc:
                    sc.tokens_used = budget.tokens_used
                    sc.cost_usd = round(budget.usd_used, 6)

        llm = (llm_factory or default_llm_factory(s))(budget, on_call)
        if hasattr(llm, "should_stop"):
            llm.should_stop = lambda: _is_cancelled(scan_id)
        if issue is not None:
            idx.ranked = pick_issue_targets(prep, idx, env, issue, llm, rec, limit=max(1, min(max_fn, 5)), sb=sb)
            if not idx.ranked:
                raise RuntimeError("Could not find code in this repository that the issue refers to")
        rec.event("ranking", f"Selected the {len(idx.ranked)} riskiest functions for deep review",
                  data={"targets": [{"key": r.key, "score": r.score, "reasons": r.reasons} for r in idx.ranked]})
        stats["targets"] = [{"key": r.key, "score": r.score, "reasons": r.reasons} for r in idx.ranked]

        _set_status(scan_id, ScanStatus.reviewing, stats=stats)
        agent = Agent(s, llm, sb, workspace, idx.codemap, idx.tests, env.baseline, rec, static_only=env.static_only)
        counts: Counter[str] = Counter()
        reviewed = 0
        stopped = None
        for i, target in enumerate(idx.ranked, 1):
            _check_cancelled(scan_id)
            rec.event("reviewing", f"[{i}/{len(idx.ranked)}] Reviewing {target.key}", data={"target": target.key})
            try:
                if issue is not None:
                    f = agent.run_issue(target, issue.text(), issue.url)
                    found = [f] if f else []
                else:
                    found = agent.run_target(target)
                for f in found:
                    save_finding(scan_id, f)
                    counts[f.status] += 1
                if issue is not None and any(f.status in ("fixed", "unverified") for f in found):
                    reviewed += 1
                    break  # the issue is solved: no need to look at other candidates
            except LLMCancelled:
                raise ScanCancelled() from None
            except BudgetExceeded as e:
                stopped = f"budget: {e}"
                rec.event("reviewing", f"Stopping early: {e}", level="warning")
                break
            except LLMUnavailable as e:
                stopped = f"llm_unavailable: {e}"
                rec.event("reviewing", f"Stopping early, no model available: {e}", level="error")
                break
            except LLMBadOutput as e:
                rec.event("reviewing", f"Skipped {target.key}: the models gave no usable answer ({e})", level="warning")
            except Exception as e:  # one bad target must not kill the scan
                log.exception("target %s failed", target.key)
                rec.event("reviewing", f"Skipped {target.key}: {type(e).__name__}: {e}", level="warning")
            reviewed += 1
        stats["review"] = {"targets_reviewed": reviewed, "findings": dict(counts), "stopped_reason": stopped}
        stats["duration_s"] = round(time.monotonic() - t_start, 1)
        _set_status(scan_id, ScanStatus.done, stats=stats, finished_at=utcnow(),
                    tokens_used=budget.tokens_used, cost_usd=round(budget.usd_used, 6))
        rec.event("done", f"Scan finished in {stats['duration_s']:.0f}s: {counts.get('fixed', 0)} fixed, "
                          f"{counts.get('unverified', 0)} unverified, "
                          f"{counts.get('proven', 0)} proven, {counts.get('suggestion', 0)} suggestions")
    except ScanCancelled:
        rec.event("cancelled", "Scan cancelled")
        with session_scope() as db:
            sc = db.get(Scan, scan_id)
            if sc:
                sc.finished_at = utcnow()
                sc.stats = stats
    except Exception as e:
        log.exception("scan %s failed", scan_id)
        rec.event("failed", f"{type(e).__name__}: {e}", level="error", data={"trace": traceback.format_exc()[-3000:]})
        with session_scope() as db:
            sc = db.get(Scan, scan_id)
            if sc:
                sc.status = ScanStatus.failed.value
                sc.error = f"{type(e).__name__}: {e}"[:2000]
                sc.finished_at = utcnow()
                sc.stats = stats
    finally:
        if sb is not None:
            sb.close()
        shutil.rmtree(workspace, ignore_errors=True)


def recover_stuck_scans() -> list[str]:
    """On worker start: scans left mid-flight by a crash are reset to queued and restarted cleanly."""
    from sqlalchemy import delete

    active = [st.value for st in ScanStatus if st.value not in ("queued", "done", "failed", "cancelled")]
    with session_scope() as db:
        # evaluation scans cannot be replayed as normal scans: close them and fail their run
        for sc in db.scalars(select(Scan).where(Scan.status.in_(active), Scan.eval_case_id.is_not(None))).all():
            sc.status = ScanStatus.failed.value
            sc.error = "Worker restarted during evaluation"
            sc.finished_at = utcnow()
        for run in db.scalars(select(EvalRun).where(EvalRun.status.in_(["mining", "running"]))).all():
            run.status = "failed"
            run.finished_at = utcnow()
            run.metrics = {**(run.metrics or {}), "error": "Worker restarted during evaluation; start a new run"}
        stuck = db.scalars(select(Scan).where(Scan.status.in_(active), Scan.eval_case_id.is_(None))).all()
        ids = [sc.id for sc in stuck]
        for sc in stuck:
            sc.status = ScanStatus.queued.value
            sc.tokens_used, sc.cost_usd = 0, 0.0
        if ids:
            db.execute(delete(Finding).where(Finding.scan_id.in_(ids)))
            db.execute(delete(AgentStep).where(AgentStep.scan_id.in_(ids)))
            for sid in ids:
                db.add(ScanEvent(scan_id=sid, stage="queued", message="Worker restarted; scan re-queued", level="warning"))
        return ids
