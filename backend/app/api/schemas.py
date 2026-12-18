"""API request/response models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agent.issue import parse_issue_url
from app.indexer.repo import RepoError, parse_github_url


class ScanCreate(BaseModel):
    repo_url: str = Field(..., examples=["https://github.com/pallets/click"])
    ref: str | None = Field(None, max_length=200, pattern=r"^[A-Za-z0-9._/\-]+$")
    max_functions: int = Field(25, ge=1, le=300)
    mode: Literal["full", "static_only", "issue"] = "full"
    target_paths: list[str] = Field(default_factory=list, max_length=20)
    issue_url: str | None = None  # set automatically when repo_url is an issue link

    @model_validator(mode="before")
    @classmethod
    def _issue_link(cls, data: Any) -> Any:
        """An issue link in repo_url switches the scan to issue mode on that repo."""
        if isinstance(data, dict):
            link = str(data.get("issue_url") or data.get("repo_url") or "").strip()
            info = parse_issue_url(link)
            if info is not None:
                data = {**data, "repo_url": info.repo_url, "issue_url": info.url, "mode": "issue"}
        return data

    @field_validator("repo_url")
    @classmethod
    def _github(cls, v: str) -> str:
        v = v.strip().removesuffix("/").removesuffix(".git")
        try:
            parse_github_url(v)
        except RepoError as e:
            raise ValueError(str(e)) from e
        return v

    @field_validator("target_paths")
    @classmethod
    def _paths(cls, v: list[str]) -> list[str]:
        for p in v:
            if ".." in p or p.startswith("/"):
                raise ValueError("target paths must be relative paths inside the repo")
        return v


def _utc(d: datetime) -> datetime:
    # SQLite drops tzinfo; all stored times are UTC
    return d if d.tzinfo else d.replace(tzinfo=UTC)


UTCDatetime = Annotated[datetime, AfterValidator(_utc)]


class Orm(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class RepoOut(Orm):
    id: str
    url: str
    owner: str
    name: str


class ScanSummary(Orm):
    id: str
    repo: RepoOut
    ref: str | None
    commit_sha: str | None
    status: str
    mode: str
    max_functions: int
    cost_usd: float
    tokens_used: int
    created_at: UTCDatetime
    started_at: UTCDatetime | None
    finished_at: UTCDatetime | None
    error: str | None
    counts: dict[str, int] = Field(default_factory=dict)
    issue_number: int | None = None  # set for scans started from a GitHub issue link


class ScanDetail(ScanSummary):
    stats: dict[str, Any]
    target_paths: list[str]


class EventOut(Orm):
    id: int
    ts: UTCDatetime
    level: str
    stage: str
    message: str
    data: dict[str, Any]


class FindingSummary(Orm):
    id: str
    scan_id: str
    file: str
    symbol: str
    start_line: int
    end_line: int
    category: str
    severity: str
    status: str
    title: str
    confidence: float
    risk_score: float
    cost_usd: float
    tokens_used: int
    pr_status: str


class FindingDetail(FindingSummary):
    description: str
    risk_reasons: list[str]
    proof_test_path: str | None
    proof_test_code: str | None
    proof_failure_output: str | None
    patch_diff: str | None
    verification: dict[str, Any]
    models_used: list[str]
    pr_url: str | None


class StepOut(Orm):
    id: int
    finding_id: str | None
    target: str
    seq: int
    kind: str
    summary: str
    detail: dict[str, Any]
    model: str | None
    tokens_in: int
    tokens_out: int
    cost_usd: float
    duration_ms: int
    ts: UTCDatetime


class EvalRunOut(Orm):
    id: str
    name: str
    config: dict[str, Any]
    status: str
    metrics: dict[str, Any]
    created_at: UTCDatetime
    finished_at: UTCDatetime | None


class EvalCaseOut(Orm):
    id: str
    repo_url: str
    buggy_sha: str
    fix_sha: str
    fix_date: str
    message: str
    src_files: list[str]
    fixed_symbols: list[str]
    outcome: str
    result: dict[str, Any]


class EvalRunDetail(EvalRunOut):
    cases: list[EvalCaseOut]


class EvalCreate(BaseModel):
    name: str = Field(..., max_length=200)
    repos: list[str] = Field(..., min_length=1, max_length=30)
    since: str = Field("2025-06-01", description="only bugs fixed after this date (memorization guard)")
    max_cases_per_repo: int = Field(10, ge=1, le=100)
    mode: Literal["agent", "baseline"] = "agent"

    @field_validator("repos")
    @classmethod
    def _repos(cls, v: list[str]) -> list[str]:
        for u in v:
            parse_github_url(u)
        return v


class GlobalStats(BaseModel):
    scans: int
    repos: int
    findings: dict[str, int]
    functions_reviewed: int
