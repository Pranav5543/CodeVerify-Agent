export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

export type ScanStatus =
  | "queued" | "cloning" | "setting_up" | "indexing" | "ranking" | "reviewing" | "done" | "failed" | "cancelled";
export type FindingStatus = "fixed" | "unverified" | "proven" | "suggestion" | "rejected";

export interface Repo { id: string; url: string; owner: string; name: string }

export interface ScanSummary {
  id: string;
  repo: Repo;
  ref: string | null;
  commit_sha: string | null;
  status: ScanStatus;
  mode: string;
  max_functions: number;
  cost_usd: number;
  tokens_used: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  counts: Partial<Record<FindingStatus, number>>;
  issue_number?: number | null;
}

export interface Target { key: string; score: number; reasons: string[] }

export interface ScanDetail extends ScanSummary {
  stats: {
    files?: { python_files: number; source: number; tests: number; skipped: Record<string, number> };
    environment?: {
      setup?: { ok?: boolean; strategy?: string[]; duration_s?: number; skipped?: boolean };
      baseline?: { passed: number; failed: number; errors: number; skipped: number; duration_s: number };
    };
    index?: { functions: number; static_issues: number };
    targets?: Target[];
    review?: { targets_reviewed: number; findings: Record<string, number>; stopped_reason: string | null };
    duration_s?: number;
    issue?: { url: string; number?: number; title?: string; state?: string; comments?: number };
  };
  target_paths: string[];
}

export interface ScanEvent { id: number; ts: string; level: string; stage: string; message: string; data: Record<string, unknown> }

export interface FindingSummary {
  id: string;
  scan_id: string;
  file: string;
  symbol: string;
  start_line: number;
  end_line: number;
  category: string;
  severity: "critical" | "high" | "medium" | "low";
  status: FindingStatus;
  title: string;
  confidence: number;
  risk_score: number;
  cost_usd: number;
  tokens_used: number;
  pr_status: string;
}

export interface FindingDetail extends FindingSummary {
  description: string;
  risk_reasons: string[];
  proof_test_path: string | null;
  proof_test_code: string | null;
  proof_failure_output: string | null;
  patch_diff: string | null;
  verification: {
    proof?: { attempt: number; outcome: string; reason?: string }[];
    fix?: { attempt: number; ok: boolean; reason: string; changed_lines?: number }[];
    regression?: { checked: boolean; scope?: string; ran?: number; new_failures: string[]; reason?: string };
    reason?: string;
  };
  models_used: string[];
  pr_url: string | null;
}

export interface Step {
  id: number;
  finding_id: string | null;
  target: string;
  seq: number;
  kind: string;
  summary: string;
  detail: Record<string, unknown>;
  model: string | null;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  duration_ms: number;
  ts: string;
}

export interface EvalRun {
  id: string;
  name: string;
  config: { repos?: string[]; since?: string; mode?: string };
  status: string;
  metrics: {
    cases_total?: number;
    cases_valid?: number;
    detection_rate?: number | null;
    proof_rate?: number | null;
    fix_rate?: number | null;
    hidden_test_pass_rate?: number | null;
    fix_precision?: number | null;
    proof_agreement_rate?: number | null;
    localization?: Record<string, number | null>;
    median_rank?: number | null;
    avg_cost_usd?: number | null;
    avg_tokens?: number | null;
    avg_duration_s?: number | null;
    outcomes?: Record<string, number>;
  };
  created_at: string;
  finished_at: string | null;
}

export interface EvalCase {
  id: string;
  repo_url: string;
  buggy_sha: string;
  fix_sha: string;
  fix_date: string;
  message: string;
  src_files: string[];
  fixed_symbols: string[];
  outcome: string;
  result: { scan_id?: string; localization_rank?: number; reason?: string; duration_s?: number; tokens?: number };
}

export interface EvalRunDetail extends EvalRun { cases: EvalCase[] }

export interface GlobalStats { scans: number; repos: number; findings: Record<string, number>; functions_reviewed: number }

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") message = body.detail;
      else if (Array.isArray(body.detail)) message = body.detail.map((d: { msg: string }) => d.msg.replace(/^Value error, /, "")).join("; ");
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, message);
  }
  return res.json() as Promise<T>;
}

export const api = {
  stats: () => request<GlobalStats>("/api/stats"),
  scans: (limit = 20) => request<ScanSummary[]>(`/api/scans?limit=${limit}`),
  scan: (id: string) => request<ScanDetail>(`/api/scans/${id}`),
  events: (id: string) => request<ScanEvent[]>(`/api/scans/${id}/events`),
  findings: (id: string, includeRejected = false) =>
    request<FindingSummary[]>(`/api/scans/${id}/findings?include_rejected=${includeRejected}`),
  finding: (id: string) => request<FindingDetail>(`/api/findings/${id}`),
  findingSteps: (id: string) => request<Step[]>(`/api/findings/${id}/steps`),
  createScan: (body: { repo_url: string; max_functions?: number; ref?: string }) =>
    request<ScanSummary>("/api/scans", { method: "POST", body: JSON.stringify(body) }),
  cancelScan: (id: string) => request<ScanSummary>(`/api/scans/${id}/cancel`, { method: "POST" }),
  evalRuns: () => request<EvalRun[]>("/api/eval/runs"),
  evalRun: (id: string) => request<EvalRunDetail>(`/api/eval/runs/${id}`),
  patchUrl: (id: string) => `${API_URL}/api/findings/${id}/patch`,
  streamUrl: (id: string, after: number) => `${API_URL}/api/scans/${id}/stream?after=${after}`,
};

export const ACTIVE: ScanStatus[] = ["queued", "cloning", "setting_up", "indexing", "ranking", "reviewing"];

export function pct(v: number | null | undefined): string {
  return v === null || v === undefined ? "–" : `${Math.round(v * 100)}%`;
}

export function shortSymbol(key: string): string {
  return key.split("::").pop() ?? key;
}

export function timeAgo(iso: string): string {
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
}

export function duration(a: string | null, b: string | null): string {
  if (!a) return "–";
  const secs = Math.max(0, ((b ? new Date(b) : new Date()).getTime() - new Date(a).getTime()) / 1000);
  return secs < 90 ? `${Math.round(secs)}s` : `${Math.round(secs / 60)} min`;
}
