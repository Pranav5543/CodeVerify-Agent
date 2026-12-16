"""Print a readable report of the latest eval run: each real bug, what the maintainers fixed,
and what CodeVerify Agent did with it.   Usage:  python scripts/eval_report.py"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.models import EvalRun, Finding, Scan  # noqa: E402
from app.db.session import session_scope  # noqa: E402
from app.indexer.repo import repo_slug  # noqa: E402

s = get_settings()
with session_scope() as db:
    run = db.scalars(select(EvalRun).order_by(EvalRun.created_at.desc())).first()
    if run is None:
        sys.exit("no eval runs yet")
    print(f"RUN {run.name} [{run.status}]  outcomes={run.metrics.get('outcomes')}\n")
    for c in run.cases:
        print("=" * 90)
        print(f"FIX COMMIT {c.fix_sha[:10]}  ({c.fix_date[:10]})  {c.message}")
        print(f"  fixed function(s): {c.fixed_symbols}")
        print(f"  outcome: {c.outcome}   localization rank: {c.result.get('localization_rank')}   "
              f"reason: {c.result.get('reason', '-')}")
        clone = s.clones_dir / repo_slug(c.repo_url)
        diff = subprocess.run(["git", "show", "--stat", "-U2", c.fix_sha, "--", *c.src_files], cwd=clone,
                              capture_output=True, text=True).stdout
        print("\n  --- WHAT THE MAINTAINERS CHANGED ---")
        print("\n".join("  " + ln for ln in diff.splitlines()[:45]))
        sid = c.result.get("scan_id")
        findings = db.scalars(select(Finding).where(Finding.scan_id == sid)).all() if sid else []
        if not findings:
            print("\n  --- CODEVERIFY AGENT: no issue reported ---")
        for f in findings:
            v = f.verification or {}
            print(f"\n  --- CODEVERIFY AGENT: [{f.status}] {f.title}")
            print("  " + f.description.replace("\n", "\n  "))
            print(f"  downgrade reason: {v.get('reason', '-')}  {v.get('detail', '')}")
            if v.get("judge"):
                print(f"  skeptic: {v['judge']}")
            if v.get("proof"):
                print(f"  proof attempts: {v['proof']}")
            if f.proof_test_code:
                print("  proof test:\n" + "\n".join("    " + ln for ln in f.proof_test_code.splitlines()[:30]))
            if f.patch_diff:
                print("  patch:\n" + "\n".join("    " + ln for ln in f.patch_diff.splitlines()[:25]))
        print()
