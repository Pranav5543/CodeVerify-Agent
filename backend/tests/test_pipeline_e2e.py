"""End-to-end: real clone, real venv, real pytest runs in the sandbox; only the LLM is scripted."""

from __future__ import annotations

from sqlalchemy import select

from app.db.models import AgentStep, Finding, Repo, Scan
from app.db.session import session_scope
from app.llm.fake import FakeLLM
from app.worker.pipeline import run_scan

GOOD_TEST = """from pkg.calc import average


def test_pp_average_empty():
    assert average([]) == 0.0
"""

GOOD_FIX = {"edits": [{"file": "pkg/calc.py", "search": "    return total / len(values)\n",
                       "replace": "    if not values:\n        return 0.0\n    return total / len(values)\n"}],
            "explanation": "guard empty input"}

# a "fix" that makes the proof pass but breaks the existing test_average
BREAKING_FIX = {"edits": [{"file": "pkg/calc.py", "search": "    return total / len(values)\n",
                           "replace": "    return 0.0\n"}], "explanation": "bad"}


def responder_factory(fix: dict):
    def responder(tier: str, purpose: str, system: str, user: str) -> dict:
        if purpose == "review":
            if "TARGET: average" in user:
                return {"issues": [{
                    "title": "average() crashes on empty input", "category": "bug", "severity": "high",
                    "line": 9, "trigger": "average([])", "expected": "0.0 per docstring",
                    "actual": "ZeroDivisionError", "explanation": "len(values) is 0", "testable": True,
                    "evidence_type": "docstring", "evidence": "an empty input returns 0.0",
                    "confidence": 0.9}]}
            return {"issues": []}
        if purpose == "prove":
            return {"test_code": GOOD_TEST, "why_it_fails_now": "division by zero"}
        if purpose == "judge":
            return {"verdict": "real_bug", "reason": "docstring promises 0.0 for empty input"}
        if purpose == "fix":
            return fix
        raise AssertionError(purpose)

    return responder


def _make_scan(url: str) -> str:
    with session_scope() as db:
        repo = db.scalar(select(Repo).where(Repo.url == url))
        if repo is None:
            repo = Repo(url=url, owner="local", name="fixture")
            db.add(repo)
            db.flush()
        scan = Scan(repo_id=repo.id, max_functions=10, token_budget=10**7)
        db.add(scan)
        db.flush()
        return scan.id


def test_scan_fixes_planted_bug(fixture_repo: str) -> None:
    scan_id = _make_scan(fixture_repo)
    run_scan(scan_id, llm_factory=lambda budget, on_call: FakeLLM(responder_factory(GOOD_FIX), budget, on_call))
    with session_scope() as db:
        scan = db.get(Scan, scan_id)
        assert scan.status == "done", scan.error
        findings = db.scalars(select(Finding).where(Finding.scan_id == scan_id)).all()
        assert len(findings) == 1
        f = findings[0]
        assert f.status == "fixed"
        assert f.symbol == "average"
        assert "if not values" in (f.patch_diff or "")
        assert f.verification["regression"]["checked"] is True
        assert f.verification["regression"]["new_failures"] == []
        assert "ZeroDivisionError" in (f.proof_failure_output or "")
        assert scan.stats["environment"]["baseline"]["passed"] == 2
        steps = db.scalars(select(AgentStep).where(AgentStep.scan_id == scan_id)).all()
        assert any("fix verified" in s.summary for s in steps)


def test_breaking_fix_is_rejected(fixture_repo: str) -> None:
    scan_id = _make_scan(fixture_repo)
    run_scan(scan_id, llm_factory=lambda budget, on_call: FakeLLM(responder_factory(BREAKING_FIX), budget, on_call))
    with session_scope() as db:
        f = db.scalars(select(Finding).where(Finding.scan_id == scan_id)).one()
        # bug is still proven by the test, but the patch broke test_average so it is not "fixed"
        assert f.status == "proven"
        assert f.patch_diff is None
        reasons = [a["reason"] for a in f.verification["fix"]]
        assert all("breaks existing tests" in r for r in reasons)


def test_skeptic_judge_blocks_intended_behaviour(fixture_repo: str) -> None:
    base = responder_factory(GOOD_FIX)

    def responder(tier: str, purpose: str, system: str, user: str) -> dict:
        if purpose == "judge":
            return {"verdict": "intended_behavior", "reason": "by design"}
        return base(tier, purpose, system, user)

    scan_id = _make_scan(fixture_repo)
    run_scan(scan_id, llm_factory=lambda budget, on_call: FakeLLM(responder, budget, on_call))
    with session_scope() as db:
        f = db.scalars(select(Finding).where(Finding.scan_id == scan_id)).one()
        assert f.status == "rejected"
        assert f.patch_diff is None
        assert f.verification["reason"] == "judge_intended_behavior"


ISSUE_BODY = """`average([])` crashes instead of returning 0.0 like the docstring says.

```python
from pkg.calc import average
average([])  # ZeroDivisionError
```
"""


def test_issue_mode_fixes_reported_bug(fixture_repo: str, monkeypatch) -> None:
    """Issue mode: read the issue, go straight to the function it names, reproduce, fix, verify."""
    import app.worker.pipeline as pipeline

    def fake_fetch(info):
        info.title, info.body, info.comments = "average() crashes on an empty list", ISSUE_BODY, []
        return info

    monkeypatch.setattr(pipeline, "fetch_issue", fake_fetch)
    seen: list[str] = []
    base = responder_factory(GOOD_FIX)

    def responder(tier: str, purpose: str, system: str, user: str) -> dict:
        seen.append(purpose)
        if purpose == "locate_issue":
            # the issue's example was really executed: average ran and raised
            assert "pkg/calc.py::average  (ran 1x" in user and "ZeroDivisionError" in user
            return {"keys": ["pkg/calc.py::average"], "why": "divides by len(values)"}
        if purpose == "read_issue":
            assert "TARGET: average" in user and "average([])" in user
            return {"relevant": True, "title": "average() crashes on empty input", "line": 9,
                    "trigger": "average([])", "expected": "0.0", "actual": "ZeroDivisionError",
                    "explanation": "len(values) is 0", "severity": "high", "category": "bug", "confidence": 0.9}
        return base(tier, purpose, system, user)

    scan_id = _make_scan(fixture_repo)
    with session_scope() as db:
        scan = db.get(Scan, scan_id)
        scan.mode = "issue"
        scan.stats = {"issue": {"url": "https://github.com/local/fixture/issues/7"}}
    run_scan(scan_id, llm_factory=lambda budget, on_call: FakeLLM(responder, budget, on_call))
    with session_scope() as db:
        scan = db.get(Scan, scan_id)
        assert scan.status == "done", scan.error
        assert scan.stats["issue"]["number"] == 7
        f = db.scalars(select(Finding).where(Finding.scan_id == scan_id)).one()
        assert f.status == "fixed"
        assert f.symbol == "average"
        assert "github.com/local/fixture/issues/7" in f.description
    assert "review" not in seen  # no blind hunting: the issue says where to look
    assert "locate_issue" in seen
    assert "ran when reproducing the issue" in scan.stats["targets"][0]["reasons"][0]


BROKEN_SETUP_TEST = """from pkg.calc import average


def test_pp_average_empty():
    assert average([1, 2]) == 0.0  # fails, but for a reason unrelated to the reported bug
"""


def test_proof_is_rewritten_once_when_the_reviewer_finds_the_test_broken(fixture_repo: str) -> None:
    """First proof fails for the wrong reason, the skeptic says so, the agent rewrites it and goes on to fix."""
    base = responder_factory(GOOD_FIX)
    calls: list[str] = []

    def responder(tier: str, purpose: str, system: str, user: str) -> dict:
        calls.append(purpose)
        if purpose == "prove":
            if "independent reviewer rejected your previous proof test" in user:
                assert "average([1, 2])" in user and "setup step" in user
                return {"test_code": GOOD_TEST, "why_it_fails_now": "division by zero"}
            return {"test_code": BROKEN_SETUP_TEST, "why_it_fails_now": "division by zero"}
        if purpose == "judge":
            if "average([1, 2])" in user:
                return {"verdict": "test_problem", "reason": "the test fails on a missing setup step"}
            return {"verdict": "real_bug", "reason": "docstring promises 0.0"}
        return base(tier, purpose, system, user)

    scan_id = _make_scan(fixture_repo)
    run_scan(scan_id, llm_factory=lambda budget, on_call: FakeLLM(responder, budget, on_call))
    with session_scope() as db:
        f = db.scalars(select(Finding).where(Finding.scan_id == scan_id)).one()
        assert f.status == "fixed"
        assert "average([1, 2])" not in (f.proof_test_code or "")
        steps = db.scalars(select(AgentStep).where(AgentStep.scan_id == scan_id)).all()
        assert any("rewriting the proof test after the review" in s.summary for s in steps)
    assert calls.count("judge") == 2
