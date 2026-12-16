"""Regression tests: untested fixes, evaluation without cache, and restart recovery."""

from __future__ import annotations

import subprocess
from urllib.parse import urlparse

from sqlalchemy import select

from app.db.models import EvalRun, Finding, Repo, Scan
from app.db.session import session_scope
from app.llm.fake import FakeLLM
from app.worker.pipeline import recover_stuck_scans, run_scan
from tests.test_pipeline_e2e import GOOD_FIX, _make_scan, responder_factory


def test_fix_without_existing_tests_is_not_marked_fixed(fixture_repo: str, tmp_path) -> None:
    repo = tmp_path / "no_tests"
    subprocess.run(["git", "clone", "-q", urlparse(fixture_repo).path, str(repo)], check=True)
    subprocess.run(["git", "rm", "-qr", "tests"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "drop tests"], cwd=repo, check=True)
    scan_id = _make_scan(repo.as_uri())
    run_scan(scan_id, llm_factory=lambda b, c: FakeLLM(responder_factory(GOOD_FIX), b, c))
    with session_scope() as db:
        f = db.scalars(select(Finding).where(Finding.scan_id == scan_id)).one()
        assert f.status == "unverified"
        assert f.patch_diff
        assert f.verification["regression"]["checked"] is False


def test_restart_does_not_replay_eval_scans_as_normal_scans() -> None:
    with session_scope() as db:
        repo = Repo(url="https://github.com/o/restart", owner="o", name="restart")
        run = EvalRun(name="r", config={}, status="running")
        db.add_all([repo, run])
        db.flush()
        normal = Scan(repo_id=repo.id, status="reviewing")
        evaluation = Scan(repo_id=repo.id, status="reviewing", mode="eval", eval_case_id="case1")
        db.add_all([normal, evaluation])
        db.flush()
        ids = normal.id, evaluation.id, run.id
    requeued = recover_stuck_scans()
    assert ids[0] in requeued and ids[1] not in requeued
    with session_scope() as db:
        assert db.get(Scan, ids[1]).status == "failed"
        assert db.get(EvalRun, ids[2]).status == "failed"
        db.get(Scan, ids[0]).status = "cancelled"


def test_eval_turns_the_llm_cache_off(monkeypatch, fixture_repo: str) -> None:
    from app.core.config import get_settings
    from app.db.models import EvalCase
    from app.eval import runner

    seen: list[bool] = []

    def router(settings, budget, on_call):
        seen.append(settings.llm_cache)
        return FakeLLM(responder_factory(GOOD_FIX), budget, on_call)

    monkeypatch.setattr(runner, "LLMRouter", router)
    s = get_settings().model_copy(update={"llm_cache": True})
    clone = s.clones_dir / runner.repo_slug(fixture_repo)
    subprocess.run(["git", "clone", "-q", urlparse(fixture_repo).path, str(clone)], check=True)
    (clone / "tests" / "test_empty.py").write_text("from pkg.calc import average\n\n\ndef test_empty():\n    assert average([]) == 0.0\n")
    calc = clone / "pkg" / "calc.py"
    buggy = subprocess.run(["git", "rev-parse", "HEAD"], cwd=clone, capture_output=True, text=True).stdout.strip()
    calc.write_text(calc.read_text().replace("    return total / len(values)\n", GOOD_FIX["edits"][0]["replace"]))
    subprocess.run(["git", "add", "-A"], cwd=clone, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "fix"], cwd=clone, check=True)
    fix = subprocess.run(["git", "rev-parse", "HEAD"], cwd=clone, capture_output=True, text=True).stdout.strip()
    with session_scope() as db:
        run = EvalRun(name="cache", config={})
        db.add(run)
        db.flush()
        case = EvalCase(run_id=run.id, repo_url=fixture_repo, buggy_sha=buggy, fix_sha=fix, fix_date="2026-01-01",
                        message="fix", src_files=["pkg/calc.py"], test_files=["tests/test_empty.py"],
                        fixed_symbols=["pkg/calc.py::average"])
        db.add(case)
        db.flush()
        case_id = case.id
    runner.run_case(s, case_id, "agent")
    assert seen == [False]
    with session_scope() as db:
        assert db.get(EvalCase, case_id).outcome == "hidden_pass"
