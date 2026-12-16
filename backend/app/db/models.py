"""Database models (SQLAlchemy 2.0, sync). Works on PostgreSQL (prod) and SQLite (dev/tests)."""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


class ScanStatus(enum.StrEnum):
    queued = "queued"
    cloning = "cloning"
    setting_up = "setting_up"
    indexing = "indexing"
    ranking = "ranking"
    reviewing = "reviewing"
    done = "done"
    failed = "failed"
    cancelled = "cancelled"


TERMINAL_STATUSES = {ScanStatus.done.value, ScanStatus.failed.value, ScanStatus.cancelled.value}


class FindingStatus(enum.StrEnum):
    fixed = "fixed"  # bug proven by a failing test AND a verified fix exists
    unverified = "unverified"  # patch passes the proof test, regressions could not be checked
    proven = "proven"  # bug proven by a failing test, no fix passed verification
    suggestion = "suggestion"  # plausible issue, could not be proven with a test
    rejected = "rejected"  # proof attempt showed the code is fine


class Severity(enum.StrEnum):
    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"


class Category(enum.StrEnum):
    bug = "bug"
    security = "security"
    error_handling = "error_handling"
    performance = "performance"
    test_gap = "test_gap"
    style = "style"


class Repo(Base):
    __tablename__ = "repos"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    url: Mapped[str] = mapped_column(String(500), unique=True)
    owner: Mapped[str] = mapped_column(String(200))
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    scans: Mapped[list[Scan]] = relationship(back_populates="repo")


class Scan(Base):
    __tablename__ = "scans"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    repo_id: Mapped[str] = mapped_column(ForeignKey("repos.id"))
    ref: Mapped[str | None] = mapped_column(String(200), nullable=True)  # branch/tag/sha requested
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=ScanStatus.queued.value, index=True)
    mode: Mapped[str] = mapped_column(String(20), default="full")  # full | static_only
    max_functions: Mapped[int] = mapped_column(Integer, default=40)
    budget_usd: Mapped[float] = mapped_column(Float, default=0.0)
    token_budget: Mapped[int] = mapped_column(Integer, default=2_000_000)
    target_paths: Mapped[list[Any]] = mapped_column(JSON, default=list)  # optional sub-paths
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0)
    eval_case_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    repo: Mapped[Repo] = relationship(back_populates="scans")
    findings: Mapped[list[Finding]] = relationship(back_populates="scan", cascade="all, delete-orphan")
    events: Mapped[list[ScanEvent]] = relationship(back_populates="scan", cascade="all, delete-orphan")


class ScanEvent(Base):
    """Append-only progress log, streamed to the dashboard."""

    __tablename__ = "scan_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scan_id: Mapped[str] = mapped_column(ForeignKey("scans.id"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    level: Mapped[str] = mapped_column(String(10), default="info")
    stage: Mapped[str] = mapped_column(String(30))
    message: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    scan: Mapped[Scan] = relationship(back_populates="events")


class Finding(Base):
    __tablename__ = "findings"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    scan_id: Mapped[str] = mapped_column(ForeignKey("scans.id"), index=True)
    file: Mapped[str] = mapped_column(String(500))
    symbol: Mapped[str] = mapped_column(String(300))
    start_line: Mapped[int] = mapped_column(Integer)
    end_line: Mapped[int] = mapped_column(Integer)
    category: Mapped[str] = mapped_column(String(30))
    severity: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), index=True)
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    risk_score: Mapped[float] = mapped_column(Float, default=0.0)
    risk_reasons: Mapped[list[Any]] = mapped_column(JSON, default=list)
    proof_test_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    proof_test_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    proof_failure_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    patch_diff: Mapped[str | None] = mapped_column(Text, nullable=True)
    verification: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    models_used: Mapped[list[Any]] = mapped_column(JSON, default=list)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0)
    pr_status: Mapped[str] = mapped_column(String(20), default="none")  # none|approved|opened|failed
    pr_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    scan: Mapped[Scan] = relationship(back_populates="findings")


class AgentStep(Base):
    """One step of the agent's work on a target: an LLM call, a tool run or a verification."""

    __tablename__ = "agent_steps"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    scan_id: Mapped[str] = mapped_column(ForeignKey("scans.id"), index=True)
    finding_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    target: Mapped[str] = mapped_column(String(500))  # file::symbol
    seq: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20))  # review|prove|fix|verify|tool
    summary: Mapped[str] = mapped_column(Text)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EvalRun(Base):
    __tablename__ = "eval_runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cases: Mapped[list[EvalCase]] = relationship(back_populates="run", cascade="all, delete-orphan")


class EvalCase(Base):
    __tablename__ = "eval_cases"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("eval_runs.id"), index=True)
    repo_url: Mapped[str] = mapped_column(String(500))
    buggy_sha: Mapped[str] = mapped_column(String(64))
    fix_sha: Mapped[str] = mapped_column(String(64))
    fix_date: Mapped[str] = mapped_column(String(40))
    message: Mapped[str] = mapped_column(Text)
    src_files: Mapped[list[Any]] = mapped_column(JSON, default=list)
    test_files: Mapped[list[Any]] = mapped_column(JSON, default=list)
    fixed_symbols: Mapped[list[Any]] = mapped_column(JSON, default=list)
    outcome: Mapped[str] = mapped_column(String(30), default="pending")
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    run: Mapped[EvalRun] = relationship(back_populates="cases")


Index("ix_findings_scan_status", Finding.scan_id, Finding.status)
