"""Risk ranking: a transparent, explainable score per function. Every point has a written reason."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from app.indexer.churn import Churn
from app.indexer.codemap import CodeMap, FunctionInfo
from app.indexer.static import SEVERITY_WEIGHT, StaticIssue

WEIGHTS = {
    "static": 2.0,
    "complexity": 1.0,
    "churn": 1.2,
    "fix_history": 1.8,
    "uncovered": 1.0,
    "risky_calls": 1.0,
    "error_handling": 1.2,
    "fragile_ops": 0.5,
    "fan_in": 0.6,
}


@dataclass
class RankedTarget:
    key: str
    fn: FunctionInfo
    score: float
    reasons: list[str] = field(default_factory=list)
    static_issues: list[StaticIssue] = field(default_factory=list)
    coverage: float | None = None


def _sat(x: float, k: float) -> float:
    """Saturating 0..1 curve so no single signal dominates."""
    return 1 - math.exp(-x / k) if x > 0 else 0.0


def issues_by_function(cm: CodeMap, issues: list[StaticIssue]) -> dict[str, list[StaticIssue]]:
    per_file: dict[str, list[FunctionInfo]] = defaultdict(list)
    for fn in cm.functions.values():
        per_file[fn.file].append(fn)
    out: dict[str, list[StaticIssue]] = defaultdict(list)
    for iss in issues:
        # innermost function containing the line
        best: FunctionInfo | None = None
        for fn in per_file.get(iss.file, []):
            if fn.start_line <= iss.line <= fn.end_line and (best is None or fn.loc < best.loc):
                best = fn
        if best is not None:
            out[best.key].append(iss)
    return out


def rank_functions(
    cm: CodeMap,
    issues: list[StaticIssue],
    churn: Churn,
    coverage: dict[str, set[int]] | None = None,
    limit: int = 40,
) -> list[RankedTarget]:
    by_fn = issues_by_function(cm, issues)
    ranked: list[RankedTarget] = []
    for key, fn in cm.functions.items():
        if fn.loc < 3 or (fn.name.startswith("__") and fn.name.endswith("__") and fn.loc < 6):
            continue
        if "abstractmethod" in fn.decorators or "overload" in fn.decorators:
            continue
        reasons: list[str] = []
        score = 0.0

        fn_issues = by_fn.get(key, [])
        if fn_issues:
            s = sum(SEVERITY_WEIGHT[i.severity] for i in fn_issues)
            score += WEIGHTS["static"] * _sat(s, 3)
            codes = ", ".join(sorted({i.code for i in fn_issues})[:4])
            reasons.append(f"{len(fn_issues)} static warning(s): {codes}")

        if fn.complexity >= 6:
            score += WEIGHTS["complexity"] * _sat(fn.complexity - 5, 8)
            reasons.append(f"high complexity ({fn.complexity} branches)")

        commits = churn.commits.get(fn.file, 0)
        if commits >= 3:
            score += WEIGHTS["churn"] * _sat(commits, max(5.0, churn.max_commits / 3))
            reasons.append(f"file changed in {commits} recent commits")
        fixes = churn.fix_commits.get(fn.file, 0)
        if fixes:
            score += WEIGHTS["fix_history"] * _sat(fixes, 4)
            reasons.append(f"file had {fixes} bug-fix commits")

        cov: float | None = None
        if coverage is not None:
            lines = coverage.get(fn.file)
            body = range(fn.start_line + 1, fn.end_line + 1)
            cov = (sum(1 for ln in body if ln in lines) / max(1, len(body))) if lines is not None else 0.0
            if cov < 0.5:
                score += WEIGHTS["uncovered"] * (1 - cov)
                reasons.append(f"low test coverage ({cov:.0%})")

        if fn.risky_call_score >= 1:
            score += WEIGHTS["risky_calls"] * _sat(fn.risky_call_score, 4)
            risky = sorted({c for c in fn.calls if c in ("open", "eval", "exec", "loads", "system", "Popen",
                                                         "execute", "urlopen", "extractall", "rmtree")})
            reasons.append("handles I/O or untrusted input" + (f" ({', '.join(risky[:3])})" if risky else ""))

        if fn.bare_excepts or fn.broad_excepts:
            score += WEIGHTS["error_handling"] * _sat(fn.bare_excepts * 2 + fn.broad_excepts, 2)
            reasons.append("swallows broad exceptions")

        if fn.index_ops >= 4:
            score += WEIGHTS["fragile_ops"] * _sat(fn.index_ops, 10)
            reasons.append(f"{fn.index_ops} indexing/division operations")

        if len(fn.callers) >= 3:
            score += WEIGHTS["fan_in"] * _sat(len(fn.callers), 10)
            reasons.append(f"called from {len(fn.callers)} places")

        # bigger functions hide more bugs, but huge ones are expensive to review: mild size prior
        score *= 0.6 + 0.4 * _sat(fn.loc, 30)
        # small base score so small repos (few risk signals) still get every non-trivial function reviewed
        score += 0.15 * _sat(fn.loc + fn.complexity * 3, 20)
        if not reasons:
            reasons.append("no specific risk signals (reviewed for coverage)")
        ranked.append(RankedTarget(key=key, fn=fn, score=round(score, 4), reasons=reasons,
                                   static_issues=fn_issues, coverage=cov))
    ranked.sort(key=lambda r: (-r.score, r.key))
    return ranked[:limit]
