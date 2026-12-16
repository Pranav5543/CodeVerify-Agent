"""Command line:  python -m app.cli <command>

  scan <github-url> [--max N] [--ref REF] [--static-only]   run a scan in this process and print results
  eval --repos URL [URL...] [--since DATE] [--cases N] [--baseline]
  open-pr <finding-id>   fork the repo and open a PR with the verified fix (asks for confirmation)
  init-db                create tables (dev); production uses `alembic upgrade head`
"""

from __future__ import annotations

import argparse
import json
import sys

from sqlalchemy import select

from app.core.config import get_settings
from app.core.logging import setup_logging
from app.db.models import EvalRun, Finding, Repo, Scan
from app.db.session import init_db, session_scope
from app.indexer.repo import parse_github_url


def cmd_scan(a: argparse.Namespace) -> int:
    from app.worker.pipeline import run_scan

    owner, name = parse_github_url(a.url)
    with session_scope() as db:
        repo = db.scalar(select(Repo).where(Repo.url == a.url)) or Repo(url=a.url, owner=owner, name=name)
        db.add(repo)
        db.flush()
        scan = Scan(repo_id=repo.id, ref=a.ref, max_functions=a.max, mode="static_only" if a.static_only else "full",
                    token_budget=get_settings().default_token_budget)
        db.add(scan)
        db.flush()
        sid = scan.id
    run_scan(sid)
    with session_scope() as db:
        scan = db.get(Scan, sid)
        print(json.dumps({"scan": sid, "status": scan.status, "error": scan.error,
                          "review": scan.stats.get("review"), "tokens": scan.tokens_used}, indent=2))
        for f in db.scalars(select(Finding).where(Finding.scan_id == sid)).all():
            print(f"[{f.status:10}] {f.severity:8} {f.file}::{f.symbol}  {f.title}")
    return 0


def cmd_eval(a: argparse.Namespace) -> int:
    from app.eval.runner import run_eval

    with session_scope() as db:
        run = EvalRun(name=a.name, config={"repos": a.repos, "since": a.since, "max_cases_per_repo": a.cases,
                                           "mode": "baseline" if a.baseline else "agent"})
        db.add(run)
        db.flush()
        rid = run.id
    run_eval(rid)
    with session_scope() as db:
        print(json.dumps(db.get(EvalRun, rid).metrics, indent=2))
    return 0


def cmd_open_pr(a: argparse.Namespace) -> int:
    """Human-in-the-loop PR: shows everything, asks for confirmation, then forks and opens the PR."""
    import os

    from github import Auth, Github

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("Set GITHUB_TOKEN (a fine-grained token for YOUR account) in your environment first.")
        return 1
    with session_scope() as db:
        f = db.get(Finding, a.finding_id)
        if f is None or f.status != "fixed" or not f.patch_diff:
            print("Only verified fixes can be sent as PRs.")
            return 1
        scan = db.get(Scan, f.scan_id)
        url, sha = scan.repo.url, scan.commit_sha
        data = {"title": f.title, "diff": f.patch_diff, "test_path": f.proof_test_path, "test": f.proof_test_code,
                "desc": f.description, "file": f.file}
    print(f"Repository: {url}\nTitle: {data['title']}\n\n{data['diff']}\n\nNew test {data['test_path']}:\n{data['test']}")
    print("\nBefore continuing: read the repo's CONTRIBUTING guide and AI policy, and make sure you can explain every line.")
    if input("Open this PR from your account? Type 'yes': ").strip() != "yes":
        print("Cancelled.")
        return 0
    owner, name = parse_github_url(url)
    gh = Github(auth=Auth.Token(token))
    upstream = gh.get_repo(f"{owner}/{name}")
    fork = gh.get_user().create_fork(upstream)
    branch = f"codeverify/fix-{a.finding_id[:8]}"
    fork.create_git_ref(f"refs/heads/{branch}", sha)
    # apply the patch to the file at the scanned commit
    import subprocess
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        content = upstream.get_contents(data["file"], ref=sha)
        Path(td, "a").mkdir()
        target = Path(td, "a", data["file"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.decoded_content)
        proc = subprocess.run(["patch", "-p1", "-d", str(Path(td, "a"))], input=data["diff"], text=True, capture_output=True)
        if proc.returncode != 0:
            print("Patch no longer applies:", proc.stderr)
            return 1
        fork.update_file(data["file"], f"Fix: {data['title']}", target.read_text(), content.sha, branch=branch)
    fork.create_file(data["test_path"], "Add regression test", data["test"], branch=branch)
    body = (f"{data['desc']}\n\n**Reproduction:** `{data['test_path']}` fails before this change and passes after it.\n\n"
            "Found with CodeVerify Agent, an AI tool I built; I reviewed and verified this change myself.")
    pr = upstream.create_pull(title=f"Fix: {data['title']}", body=body, head=f"{fork.owner.login}:{branch}",
                              base=upstream.default_branch)
    with session_scope() as db:
        f = db.get(Finding, a.finding_id)
        f.pr_status, f.pr_url = "opened", pr.html_url
    print("Opened:", pr.html_url)
    return 0


def main(argv: list[str] | None = None) -> int:
    s = get_settings()
    setup_logging(s.log_level)
    p = argparse.ArgumentParser(prog="codeverify")
    sub = p.add_subparsers(dest="cmd", required=True)
    sc = sub.add_parser("scan")
    sc.add_argument("url")
    sc.add_argument("--max", type=int, default=s.default_max_functions)
    sc.add_argument("--ref")
    sc.add_argument("--static-only", action="store_true")
    ev = sub.add_parser("eval")
    ev.add_argument("--repos", nargs="+", required=True)
    ev.add_argument("--since", default="2025-06-01")
    ev.add_argument("--cases", type=int, default=10)
    ev.add_argument("--name", default="cli-eval")
    ev.add_argument("--baseline", action="store_true")
    pr = sub.add_parser("open-pr")
    pr.add_argument("finding_id")
    sub.add_parser("init-db")
    a = p.parse_args(argv)
    init_db()
    return {"scan": cmd_scan, "eval": cmd_eval, "open-pr": cmd_open_pr, "init-db": lambda _: 0}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
