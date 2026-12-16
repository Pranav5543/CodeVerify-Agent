"""Eval harness: replay real historical bugs and grade the agent against the developers' own tests.

For each mined case (buggy commit B, fix commit F, developer test files T):
  1. Validate the case: T must contain tests that FAIL on B and PASS on F ("fail-to-pass", F2P).
     Cases without F2P tests are discarded (the developers' tests don't capture the bug).
  2. Localization: rank all functions of B with the normal ranker; record the rank of the fixed function.
  3. Agent (localized): run the normal agent on the fixed function(s) only. T is NOT visible to it.
  4. Hidden-test grading: apply the agent's patch to B, add T, run the F2P tests. All pass = true fix.
     Also run the agent's own proof test against the developers' fix F: if it passes, the agent's
     test agrees with the real fix (evidence the proof targeted the real bug, not something else).
  "baseline" mode replaces 3 with a single LLM call ("this function has a bug, fix it") for comparison.
"""

from __future__ import annotations

import logging
import shutil
import statistics
import subprocess
import time
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.agent import prompts
from app.agent.context import build_context
from app.agent.loop import Agent, FindingResult
from app.agent.patch import PatchError, apply_edits
from app.core.config import Settings, get_settings
from app.db.models import EvalCase, EvalRun, Repo, Scan, ScanStatus, utcnow
from app.db.session import session_scope
from app.eval.miner import mine_cases
from app.indexer.repo import checkout, clone_repo, discover_files, parse_github_url, repo_slug
from app.llm.router import Budget, BudgetExceeded, LLMClient, LLMRouter, LLMUnavailable
from app.sandbox.factory import make_sandbox
from app.sandbox.testrunner import run_pytest
from app.worker.pipeline import DbRecorder, Prepared, index_and_rank, save_finding, setup_and_baseline

log = logging.getLogger(__name__)


def _git_show(clone: Path, sha: str, path: str) -> str | None:
    p = subprocess.run(["git", "show", f"{sha}:{path}"], cwd=clone, capture_output=True, text=True, errors="replace")
    return p.stdout if p.returncode == 0 else None


def _set_case(case_id: str, outcome: str, result: dict[str, Any]) -> None:
    with session_scope() as db:
        c = db.get(EvalCase, case_id)
        if c:
            c.outcome = outcome
            c.result = result


def run_case(s: Settings, case_id: str, mode: str, llm_factory: Any = None) -> None:
    with session_scope() as db:
        c = db.get(EvalCase, case_id)
        assert c is not None
        url, buggy, fix, src_files, test_files, symbols = (c.repo_url, c.buggy_sha, c.fix_sha, list(c.src_files),
                                                           list(c.test_files), list(c.fixed_symbols))
        owner, name = parse_github_url(url) if url.startswith("https://") else ("local", "repo")
        repo = db.scalar(select(Repo).where(Repo.url == url)) or Repo(url=url, owner=owner, name=name)
        db.add(repo)
        db.flush()
        scan = Scan(repo_id=repo.id, ref=buggy, commit_sha=buggy, status=ScanStatus.reviewing.value,
                    mode="eval", eval_case_id=case_id, started_at=utcnow(), max_functions=len(symbols),
                    token_budget=s.default_token_budget)
        db.add(scan)
        db.flush()
        scan_id = scan.id
    rec = DbRecorder(scan_id)
    t0 = time.monotonic()
    clone = s.clones_dir / repo_slug(url)
    ws = s.workspaces_dir / f"eval_{case_id}"
    result: dict[str, Any] = {"scan_id": scan_id}
    sb = None
    try:
        checkout(clone, buggy)
        if ws.exists():
            shutil.rmtree(ws)
        shutil.copytree(clone, ws, ignore=shutil.ignore_patterns(".git"), symlinks=True)
        inv = discover_files(ws, s.max_file_bytes, s.max_repo_files)
        prep = Prepared(clone, ws, buggy, inv)
        sb = make_sandbox(s, ws)

        env = setup_and_baseline(s, sb, prep, rec, want_coverage=False)
        if env.static_only:
            _set_case(case_id, "setup_failed", {**result, "env": env.info})
            return

        # --- 1. validate case: find fail-to-pass developer tests -----------------------------------
        buggy_src = {p: (ws / p).read_text(encoding="utf-8") for p in src_files if (ws / p).exists()}
        dev_tests = {p: _git_show(clone, fix, p) for p in test_files}
        dev_tests = {p: t for p, t in dev_tests.items() if t is not None}
        orig_tests = {p: ((ws / p).read_text(encoding="utf-8") if (ws / p).exists() else None) for p in dev_tests}

        def put_dev_tests() -> None:
            for p, t in dev_tests.items():
                sb.write(p, t)

        def restore_tests() -> None:
            for p, t in orig_tests.items():
                if t is None:
                    sb.delete(p)
                else:
                    sb.write(p, t)

        def put_src(files: dict[str, str]) -> None:
            for p, t in files.items():
                sb.write(p, t)

        fixed_src = {p: _git_show(clone, fix, p) or "" for p in src_files}
        put_dev_tests()
        on_buggy = run_pytest(sb, list(dev_tests), s.test_timeout_s)
        put_src(fixed_src)
        on_fixed = run_pytest(sb, list(dev_tests), s.test_timeout_s)
        put_src(buggy_src)
        restore_tests()
        f2p = sorted((set(on_buggy.failed) | set(on_buggy.errors)) & on_fixed.passed)
        p2p = sorted(on_buggy.passed & on_fixed.passed)
        result["f2p_tests"] = f2p[:50]
        if not f2p:
            _set_case(case_id, "invalid_case", {**result, "reason": "developer tests do not fail on the buggy commit"})
            return

        # --- 2. localization ------------------------------------------------------------------------
        full = index_and_rank(prep, None, limit=10**9)
        positions = [i + 1 for i, r in enumerate(full.ranked) if r.key in symbols]
        result["localization_rank"] = min(positions) if positions else None
        result["functions_total"] = len(full.ranked)
        targets = [r for r in full.ranked if r.key in symbols]
        if not targets:
            _set_case(case_id, "error", {**result, "reason": "fixed function not found in code map"})
            return

        # --- 3. run agent (or single-shot baseline) on the fixed function(s) ------------------------
        budget = Budget(token_limit=s.default_token_budget)
        llm: LLMClient = (llm_factory or (lambda b, cb: LLMRouter(s.model_copy(update={"llm_cache": False}), b, cb)))(budget, lambda *_: None)
        patched: dict[str, str] | None = None
        findings: list[FindingResult] = []
        if mode == "baseline":
            patched = _baseline_fix(s, llm, ws, full, targets[0].key, rec)
            result["baseline_patch"] = bool(patched)
        else:
            agent = Agent(s, llm, sb, ws, full.codemap, full.tests, env.baseline, rec)
            for t in targets:
                for f in agent.run_target(t):
                    save_finding(scan_id, f)
                    findings.append(f)
            fixed = [f for f in findings if f.status == "fixed"]
            candidates = fixed or [f for f in findings if f.status == "unverified"]
            if candidates:
                patched = candidates[0].patched_files
            result["agent"] = {"statuses": [f.status for f in findings], "detected": any(f.status != "rejected" for f in findings),
                               "proven": any(f.status in ("proven", "unverified", "fixed") for f in findings), "fixed": bool(fixed)}
            # proof agreement: does the agent's proof test pass on the developers' real fix?
            proofs = [f for f in findings if f.proof_test_code]
            if proofs:
                put_src(fixed_src)
                agree = []
                for f in proofs:
                    sb.write(f.proof_test_path or "tests/test_pp_eval.py", f.proof_test_code or "")
                    agree.append(run_pytest(sb, [f.proof_test_path or ""], s.proof_test_timeout_s).all_passed)
                    sb.delete(f.proof_test_path or "")
                put_src(buggy_src)
                result["proof_agrees_with_real_fix"] = agree

        # --- 4. hidden-test grading -----------------------------------------------------------------
        if patched:
            put_src(patched)
            put_dev_tests()
            graded = run_pytest(sb, list(dev_tests), s.test_timeout_s)
            f2p_pass = all(t in graded.passed for t in f2p)
            p2p_broken = sorted(t for t in p2p if t not in graded.passed)
            put_src(buggy_src)
            restore_tests()
            result["hidden"] = {"f2p_pass": f2p_pass, "p2p_broken": p2p_broken[:20]}
            outcome = "hidden_pass" if f2p_pass and not p2p_broken else "hidden_fail"
        elif mode == "baseline":
            outcome = "no_patch"
        else:
            st = result["agent"]
            outcome = "proven_no_fix" if st["proven"] else ("suggestion_only" if st["detected"] else "not_detected")
        result["tokens"] = budget.tokens_used
        result["cost_usd"] = round(budget.usd_used, 6)
        result["duration_s"] = round(time.monotonic() - t0, 1)
        _set_case(case_id, outcome, result)
    except (BudgetExceeded, LLMUnavailable) as e:
        _set_case(case_id, "error", {**result, "reason": f"{type(e).__name__}: {e}"})
    except Exception as e:
        log.exception("eval case %s failed", case_id)
        _set_case(case_id, "error", {**result, "reason": f"{type(e).__name__}: {e}"[:1000]})
    finally:
        if sb is not None:
            sb.close()
        shutil.rmtree(ws, ignore_errors=True)
        with session_scope() as db:
            sc = db.get(Scan, scan_id)
            if sc:
                sc.status = ScanStatus.done.value
                sc.finished_at = utcnow()


def _baseline_fix(s: Settings, llm: LLMClient, ws: Path, idx: Any, key: str, rec: DbRecorder) -> dict[str, str] | None:
    ctx = build_context(ws, idx.codemap, key, [], idx.tests)
    data, meta = llm.complete_json("strong", prompts.BASELINE_FIX_SYSTEM, ctx.render(include_file=True), "baseline_fix")
    rec.step(key, "fix", f"single-shot baseline via {meta.model}", {"response": data}, meta=meta)
    try:
        patch = apply_edits(ws, data.get("edits") or [], {idx.codemap.functions[key].file})
    except PatchError:
        return None
    files = dict(patch.updated)
    for p, t in patch.originals.items():
        (ws / p).write_text(t, encoding="utf-8")
    return files


def compute_metrics(cases: list[EvalCase]) -> dict[str, Any]:
    valid = [c for c in cases if c.outcome not in ("invalid_case", "setup_failed", "pending", "error")]
    n = len(valid)

    def rate(pred: Any) -> float | None:
        return round(sum(1 for c in valid if pred(c)) / n, 4) if n else None

    ranks = [c.result.get("localization_rank") for c in valid if c.result.get("localization_rank")]
    agree = [a for c in valid for a in c.result.get("proof_agrees_with_real_fix", [])]
    costs = [c.result.get("cost_usd", 0.0) for c in valid]
    tokens = [c.result.get("tokens", 0) for c in valid]
    durs = [c.result.get("duration_s", 0.0) for c in valid]
    fixed = [c for c in valid if c.result.get("agent", {}).get("fixed") or c.result.get("baseline_patch")]
    return {
        "cases_total": len(cases),
        "cases_valid": n,
        "excluded": {k: sum(1 for c in cases if c.outcome == k) for k in ("invalid_case", "setup_failed", "error")},
        "detection_rate": rate(lambda c: c.result.get("agent", {}).get("detected")),
        "proof_rate": rate(lambda c: c.result.get("agent", {}).get("proven")),
        "fix_rate": rate(lambda c: c.result.get("agent", {}).get("fixed")),
        "hidden_test_pass_rate": rate(lambda c: c.outcome == "hidden_pass"),
        "fix_precision": round(sum(1 for c in fixed if c.outcome == "hidden_pass") / len(fixed), 4) if fixed else None,
        "proof_agreement_rate": round(sum(agree) / len(agree), 4) if agree else None,
        "localization": {f"top{k}": round(sum(1 for r in ranks if r <= k) / n, 4) if n else None for k in (1, 5, 10, 25)},
        "median_rank": statistics.median(ranks) if ranks else None,
        "avg_cost_usd": round(statistics.mean(costs), 6) if costs else None,
        "avg_tokens": int(statistics.mean(tokens)) if tokens else None,
        "avg_duration_s": round(statistics.mean(durs), 1) if durs else None,
        "outcomes": {o: sum(1 for c in cases if c.outcome == o) for o in sorted({c.outcome for c in cases})},
    }


def run_eval(run_id: str, llm_factory: Any = None, settings: Settings | None = None) -> None:
    s = settings or get_settings()
    with session_scope() as db:
        run = db.get(EvalRun, run_id)
        assert run is not None
        if run.status != "queued":  # a retried job must not mine and add the same cases twice
            log.info("eval run %s already %s, skipping", run_id, run.status)
            return
        cfg = dict(run.config)
        run.status = "mining"
    try:
        for url in cfg["repos"]:
            clone = s.clones_dir / repo_slug(url)
            if not (clone / ".git").exists():
                clone_repo(url, clone)
            else:
                subprocess.run(["git", "fetch", "--quiet", "--filter=blob:none", "origin"], cwd=clone, capture_output=True, timeout=600)
            mined = mine_cases(clone, cfg.get("since", "2025-06-01"), cfg.get("max_cases_per_repo", 10))
            with session_scope() as db:
                for m in mined:
                    db.add(EvalCase(run_id=run_id, repo_url=url, buggy_sha=m.buggy_sha, fix_sha=m.fix_sha,
                                    fix_date=m.date, message=m.message, src_files=m.src_files,
                                    test_files=m.test_files, fixed_symbols=m.fixed_symbols))
        with session_scope() as db:
            run = db.get(EvalRun, run_id)
            run.status = "running"
            ids = [c.id for c in run.cases]
        for cid in ids:
            run_case(s, cid, cfg.get("mode", "agent"), llm_factory)
            with session_scope() as db:
                run = db.get(EvalRun, run_id)
                run.metrics = compute_metrics(list(run.cases))
        with session_scope() as db:
            run = db.get(EvalRun, run_id)
            run.status = "done"
            run.finished_at = utcnow()
            run.metrics = compute_metrics(list(run.cases))
    except Exception as e:
        log.exception("eval run failed")
        with session_scope() as db:
            run = db.get(EvalRun, run_id)
            run.status = "failed"
            run.metrics = {**(run.metrics or {}), "error": str(e)[:1000]}
