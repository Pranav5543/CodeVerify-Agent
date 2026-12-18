"""HTTP API."""

from __future__ import annotations

import asyncio
import hmac
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload
from sse_starlette.sse import EventSourceResponse

from app.api import schemas as S
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.db.models import TERMINAL_STATUSES, AgentStep, EvalCase, EvalRun, Finding, Repo, Scan, ScanEvent, ScanStatus
from app.db.session import get_db, init_db, session_scope
from app.indexer.repo import parse_github_url
from app.worker.queue import enqueue

settings = get_settings()
setup_logging(settings.log_level, json_logs=settings.env == "prod")

@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    if settings.env != "prod":
        init_db()  # prod uses `alembic upgrade head`
    print("\n  CodeVerify Agent API is running:  http://localhost:8000"
          "\n  Health: http://localhost:8000/api/health   Docs: http://localhost:8000/docs\n", flush=True)
    yield


app = FastAPI(title="CodeVerify Agent API", version="1.0.0", lifespan=lifespan,
              description="Finds bugs in Python repos and proves every fix with a test.")
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["GET", "POST"],
                   allow_headers=["*"])


def require_admin(x_admin_token: str = Header(default="")) -> None:
    if not settings.admin_token or not hmac.compare_digest(x_admin_token, settings.admin_token):
        raise HTTPException(status_code=401, detail="admin token required")


def _is_admin(token: str) -> bool:
    return bool(settings.admin_token) and hmac.compare_digest(token, settings.admin_token)


def _counts(db: Session, scan_ids: list[str]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {sid: {} for sid in scan_ids}
    if not scan_ids:
        return out
    rows = db.execute(select(Finding.scan_id, Finding.status, func.count()).where(Finding.scan_id.in_(scan_ids))
                      .group_by(Finding.scan_id, Finding.status)).all()
    for sid, status, n in rows:
        out[sid][status] = n
    return out


def _issue_number(scan: Scan) -> int | None:
    issue = (scan.stats or {}).get("issue") or {}
    if isinstance(issue.get("number"), int):
        return issue["number"]
    m = re.search(r"/issues/(\d+)", str(issue.get("url") or ""))
    return int(m.group(1)) if m else None


def _scan_out(scan: Scan, counts: dict[str, int], detail: bool = False) -> S.ScanSummary:
    model = S.ScanDetail if detail else S.ScanSummary
    return model.model_validate({**{c: getattr(scan, c) for c in model.model_fields if hasattr(scan, c)},
                                 "repo": S.RepoOut.model_validate(scan.repo), "counts": counts,
                                 "issue_number": _issue_number(scan)})


# ----------------------------------------------------------------------------------------- health
_STARTED_AT = datetime.now(UTC)


def _db_ok() -> bool:
    with session_scope() as db:
        db.execute(select(1))
    return True


async def _health_data() -> dict[str, object]:
    """Never hangs: the database check gives up after 3 seconds."""
    try:
        db_ok = await asyncio.wait_for(asyncio.to_thread(_db_ok), timeout=3)
    except Exception:
        db_ok = False
    return {"status": "ok" if db_ok else "degraded", "service": "CodeVerify Agent API", "version": app.version,
            "database": "ok" if db_ok else "unreachable", "queue": settings.queue_mode,
            "sandbox": settings.sandbox_backend,
            "uptime_seconds": int((datetime.now(UTC) - _STARTED_AT).total_seconds())}


@app.get("/api/health")
async def health() -> dict[str, object]:
    return await _health_data()


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home() -> str:
    h = await _health_data()
    ok = h["status"] == "ok"
    up = int(h["uptime_seconds"])  # type: ignore[call-overload]
    uptime = f"{up // 3600}h {up % 3600 // 60}m" if up >= 3600 else f"{up // 60}m {up % 60}s"
    dot, label = ("#16a34a", "API is running") if ok else ("#d97706", "API is running, database not responding")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>CodeVerify Agent API</title>
<style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#f6f7f9;
font-family:system-ui,-apple-system,"Segoe UI",sans-serif;color:#1f2937}}
.card{{background:#fff;border:1px solid #e5e7eb;border-radius:12px;padding:32px 36px;width:min(420px,90vw)}}
h1{{font-size:20px;margin:0 0 6px}}.st{{display:flex;align-items:center;gap:8px;font-weight:600;margin:14px 0 18px}}
.dot{{width:10px;height:10px;border-radius:50%;background:{dot}}}
dl{{display:grid;grid-template-columns:auto 1fr;gap:6px 16px;margin:0 0 22px;font-size:14px}}
dt{{color:#6b7280}}dd{{margin:0}}a{{color:#2563eb;text-decoration:none;font-size:14px;margin-right:16px}}
a:hover{{text-decoration:underline}}</style></head><body><main class="card">
<h1>CodeVerify Agent API</h1><div class="st"><span class="dot"></span>{label}</div>
<dl><dt>Version</dt><dd>{h["version"]}</dd><dt>Database</dt><dd>{h["database"]}</dd>
<dt>Uptime</dt><dd>{uptime}</dd></dl>
<a href="/docs">API docs</a><a href="/api/health">Health JSON</a></main></body></html>"""


@app.get("/api/stats", response_model=S.GlobalStats)
def stats(db: Session = Depends(get_db)) -> S.GlobalStats:
    by_status = dict(db.execute(select(Finding.status, func.count()).group_by(Finding.status)).all())
    reviewed = 0
    for st in db.scalars(select(Scan.stats).where(Scan.status == "done")).all():
        reviewed += int((st or {}).get("review", {}).get("targets_reviewed", 0))
    return S.GlobalStats(scans=db.scalar(select(func.count()).select_from(Scan)) or 0,
                         repos=db.scalar(select(func.count()).select_from(Repo)) or 0,
                         findings=by_status, functions_reviewed=reviewed)


# ----------------------------------------------------------------------------------------- scans
@app.post("/api/scans", response_model=S.ScanSummary, status_code=201)
def create_scan(body: S.ScanCreate, db: Session = Depends(get_db), x_admin_token: str = Header(default="")) -> S.ScanSummary:
    admin = _is_admin(x_admin_token)
    if not admin:
        since = datetime.now(UTC) - timedelta(days=1)
        today = db.scalar(select(func.count()).select_from(Scan).where(Scan.created_at >= since, Scan.eval_case_id.is_(None))) or 0
        if today >= settings.public_scans_per_day:
            raise HTTPException(429, "Daily public scan limit reached. Browse existing results or try tomorrow.")
        active = db.scalar(select(func.count()).select_from(Scan).where(Scan.status.notin_(TERMINAL_STATUSES), Scan.eval_case_id.is_(None))) or 0
        if active >= 5:
            raise HTTPException(429, "Too many scans in progress. Please try again in a few minutes.")
        body.max_functions = min(body.max_functions, 30)
    owner, name = parse_github_url(body.repo_url)
    repo = db.scalar(select(Repo).where(Repo.url == body.repo_url))
    if repo is None:
        repo = Repo(url=body.repo_url, owner=owner, name=name)
        db.add(repo)
        db.flush()
    issue_stats = {"issue": {"url": body.issue_url}} if body.mode == "issue" and body.issue_url else {}
    max_functions = min(body.max_functions, 5) if issue_stats else body.max_functions
    scan = Scan(repo_id=repo.id, ref=body.ref, mode=body.mode, max_functions=max_functions,
                budget_usd=settings.default_budget_usd, token_budget=settings.default_token_budget,
                target_paths=body.target_paths, stats=issue_stats)
    db.add(scan)
    db.flush()
    db.add(ScanEvent(scan_id=scan.id, stage="queued",
                     message=f"Scan queued for issue {body.issue_url}" if issue_stats else "Scan queued"))
    db.commit()
    enqueue("scan_job", scan.id)
    db.refresh(scan)
    return _scan_out(scan, {})


@app.get("/api/scans", response_model=list[S.ScanSummary])
def list_scans(limit: int = Query(20, le=100), offset: int = 0, repo: str | None = None,
               db: Session = Depends(get_db)) -> list[S.ScanSummary]:
    q = select(Scan).options(selectinload(Scan.repo)).where(Scan.eval_case_id.is_(None))
    if repo:
        q = q.join(Repo).where(Repo.url == repo)
    scans = db.scalars(q.order_by(Scan.created_at.desc()).limit(limit).offset(offset)).all()
    counts = _counts(db, [s.id for s in scans])
    return [_scan_out(s, counts[s.id]) for s in scans]


def _get_scan(db: Session, scan_id: str) -> Scan:
    scan = db.get(Scan, scan_id)
    if scan is None:
        raise HTTPException(404, "scan not found")
    return scan


@app.get("/api/scans/{scan_id}", response_model=S.ScanDetail)
def get_scan(scan_id: str, db: Session = Depends(get_db)) -> S.ScanSummary:
    scan = _get_scan(db, scan_id)
    return _scan_out(scan, _counts(db, [scan.id])[scan.id], detail=True)


@app.post("/api/scans/{scan_id}/cancel", response_model=S.ScanSummary)
def cancel_scan(scan_id: str, db: Session = Depends(get_db)) -> S.ScanSummary:
    scan = _get_scan(db, scan_id)
    if scan.status not in TERMINAL_STATUSES:
        scan.status = ScanStatus.cancelled.value
        db.add(ScanEvent(scan_id=scan.id, stage="cancelled", message="Cancellation requested"))
        db.commit()
    return _scan_out(scan, _counts(db, [scan.id])[scan.id])


@app.get("/api/scans/{scan_id}/events", response_model=list[S.EventOut])
def scan_events(scan_id: str, after: int = 0, limit: int = Query(500, le=2000), db: Session = Depends(get_db)) -> list[ScanEvent]:
    _get_scan(db, scan_id)
    return list(db.scalars(select(ScanEvent).where(ScanEvent.scan_id == scan_id, ScanEvent.id > after)
                           .order_by(ScanEvent.id).limit(limit)).all())


@app.get("/api/scans/{scan_id}/stream")
async def scan_stream(scan_id: str, request: Request, after: int = 0) -> EventSourceResponse:
    """Server-Sent Events: progress events + status, until the scan reaches a terminal state."""

    def poll(last: int) -> tuple[list[dict], str | None]:
        with session_scope() as db:
            scan = db.get(Scan, scan_id)
            if scan is None:
                return [], None
            evs = db.scalars(select(ScanEvent).where(ScanEvent.scan_id == scan_id, ScanEvent.id > last)
                             .order_by(ScanEvent.id).limit(200)).all()
            return [S.EventOut.model_validate(e).model_dump(mode="json") for e in evs], scan.status

    async def gen() -> AsyncIterator[dict]:
        last = after
        idle = 0
        while not await request.is_disconnected():
            evs, status = await asyncio.to_thread(poll, last)
            if status is None:
                yield {"event": "error", "data": json.dumps({"detail": "scan not found"})}
                return
            for e in evs:
                last = e["id"]
                yield {"event": "progress", "id": str(e["id"]), "data": json.dumps(e)}
            yield {"event": "status", "data": json.dumps({"status": status})}
            if status in TERMINAL_STATUSES and not evs:
                return
            idle = 0 if evs else idle + 1
            await asyncio.sleep(1.0 if idle < 30 else 3.0)

    return EventSourceResponse(gen(), ping=15)


@app.get("/api/scans/{scan_id}/findings", response_model=list[S.FindingSummary])
def scan_findings(scan_id: str, status: str | None = None, include_rejected: bool = False,
                  db: Session = Depends(get_db)) -> list[Finding]:
    _get_scan(db, scan_id)
    q = select(Finding).where(Finding.scan_id == scan_id)
    if status:
        q = q.where(Finding.status == status)
    elif not include_rejected:
        q = q.where(Finding.status != "rejected")
    order = {"fixed": 0, "unverified": 1, "proven": 2, "suggestion": 3, "rejected": 4}
    sev = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    items = list(db.scalars(q).all())
    items.sort(key=lambda f: (order.get(f.status, 9), sev.get(f.severity, 9), -f.risk_score))
    return items


@app.get("/api/scans/{scan_id}/steps", response_model=list[S.StepOut])
def scan_steps(scan_id: str, target: str | None = None, limit: int = Query(500, le=5000), db: Session = Depends(get_db)) -> list[AgentStep]:
    q = select(AgentStep).where(AgentStep.scan_id == scan_id)
    if target:
        q = q.where(AgentStep.target == target)
    return list(db.scalars(q.order_by(AgentStep.seq).limit(limit)).all())


# ----------------------------------------------------------------------------------------- findings
def _get_finding(db: Session, fid: str) -> Finding:
    f = db.get(Finding, fid)
    if f is None:
        raise HTTPException(404, "finding not found")
    return f


@app.get("/api/findings/{finding_id}", response_model=S.FindingDetail)
def get_finding(finding_id: str, db: Session = Depends(get_db)) -> Finding:
    return _get_finding(db, finding_id)


@app.get("/api/findings/{finding_id}/steps", response_model=list[S.StepOut])
def finding_steps(finding_id: str, db: Session = Depends(get_db)) -> list[AgentStep]:
    f = _get_finding(db, finding_id)
    target = f"{f.file}::{f.symbol}"
    # review step has no finding id (it happens before findings exist), so include the target's review
    q = select(AgentStep).where(AgentStep.scan_id == f.scan_id, AgentStep.target == target,
                                (AgentStep.finding_id == finding_id) | (AgentStep.finding_id.is_(None)))
    return list(db.scalars(q.order_by(AgentStep.seq)).all())


@app.get("/api/findings/{finding_id}/patch", response_class=PlainTextResponse)
def finding_patch(finding_id: str, db: Session = Depends(get_db)) -> str:
    f = _get_finding(db, finding_id)
    if not f.patch_diff:
        raise HTTPException(404, "no verified patch for this finding")
    test = ""
    if f.proof_test_code and f.proof_test_path:
        lines = f.proof_test_code.splitlines()
        test = (f"--- /dev/null\n+++ b/{f.proof_test_path}\n@@ -0,0 +1,{len(lines)} @@\n"
                + "".join(f"+{ln}\n" for ln in lines))
    return f.patch_diff + test


@app.post("/api/findings/{finding_id}/approve", response_model=S.FindingDetail, dependencies=[Depends(require_admin)])
def approve_finding(finding_id: str, db: Session = Depends(get_db)) -> Finding:
    """Human review gate. Approving only marks the fix; PRs are opened by a human with `codeverify open-pr`."""
    f = _get_finding(db, finding_id)
    if f.status != "fixed":
        raise HTTPException(400, "only verified fixes can be approved")
    f.pr_status = "approved"
    db.commit()
    return f


# ----------------------------------------------------------------------------------------- eval
@app.get("/api/eval/runs", response_model=list[S.EvalRunOut])
def eval_runs(db: Session = Depends(get_db)) -> list[EvalRun]:
    return list(db.scalars(select(EvalRun).order_by(EvalRun.created_at.desc()).limit(50)).all())


@app.get("/api/eval/runs/{run_id}", response_model=S.EvalRunDetail)
def eval_run(run_id: str, db: Session = Depends(get_db)) -> EvalRun:
    run = db.get(EvalRun, run_id, options=[selectinload(EvalRun.cases)])
    if run is None:
        raise HTTPException(404, "eval run not found")
    return run


@app.post("/api/eval/runs", response_model=S.EvalRunOut, status_code=201, dependencies=[Depends(require_admin)])
def create_eval(body: S.EvalCreate, db: Session = Depends(get_db)) -> EvalRun:
    run = EvalRun(name=body.name, config=body.model_dump())
    db.add(run)
    db.commit()
    enqueue("eval_job", run.id)
    return run


@app.get("/api/eval/cases/{case_id}", response_model=S.EvalCaseOut)
def eval_case(case_id: str, db: Session = Depends(get_db)) -> EvalCase:
    c = db.get(EvalCase, case_id)
    if c is None:
        raise HTTPException(404, "case not found")
    return c
