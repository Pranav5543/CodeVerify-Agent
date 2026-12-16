"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { ErrorNote, Loading, Section } from "@/components/ui";
import { api, pct } from "@/lib/api";

const OUTCOME_LABEL: Record<string, string> = {
  hidden_pass: "Fixed, developers' tests pass",
  hidden_fail: "Fixed, but developers' tests fail",
  proven_no_fix: "Proven, no fix",
  suggestion_only: "Flagged, not proven",
  not_detected: "Missed",
  no_patch: "No usable patch",
  invalid_case: "Excluded: tests don't catch the bug",
  setup_failed: "Excluded: install failed",
  error: "Error",
  pending: "Pending",
};

export default function EvalPage() {
  const runs = useQuery({ queryKey: ["evalRuns"], queryFn: api.evalRuns });
  const [selected, setSelected] = useState<string | null>(null);
  const runId = selected ?? runs.data?.find((r) => r.status === "done")?.id ?? runs.data?.[0]?.id ?? null;
  const run = useQuery({ queryKey: ["evalRun", runId], queryFn: () => api.evalRun(runId!), enabled: !!runId });
  const m = run.data?.metrics;

  const chart = m
    ? [
        { name: "Flagged", value: (m.detection_rate ?? 0) * 100 },
        { name: "Proven", value: (m.proof_rate ?? 0) * 100 },
        { name: "Fixed", value: (m.fix_rate ?? 0) * 100 },
        { name: "Dev tests pass", value: (m.hidden_test_pass_rate ?? 0) * 100 },
      ]
    : [];

  return (
    <>
      <div className="pt-10">
        <h1 className="text-3xl font-bold tracking-tight">How accurate is it?</h1>
        <p className="mt-3 max-w-[68ch] text-[15px] text-ink-soft">
          We replay real bugs that maintainers fixed in popular repositories, starting from the code just before the fix.
          The agent never sees the maintainers&apos; tests. Its patch only counts as correct if those hidden tests pass.
          Only bugs fixed after the model&apos;s training data are used, so it can&apos;t just remember the answer.
        </p>
      </div>

      {runs.isLoading && <Loading what="evaluation runs" />}
      {runs.isError && <ErrorNote message={runs.error.message} />}
      {runs.data?.length === 0 && <p className="mt-8 text-sm text-ink-soft">No evaluation has been run yet.</p>}

      {!!runs.data?.length && (
        <label className="mt-6 flex items-center gap-3 text-sm">
          Run
          <select value={runId ?? ""} onChange={(e) => setSelected(e.target.value)} className="rounded border border-rule bg-sheet px-2 py-1">
            {runs.data.map((r) => (
              <option key={r.id} value={r.id}>{r.name} ({r.config.mode ?? "agent"}, {r.status})</option>
            ))}
          </select>
        </label>
      )}

      {m && (
        <>
          <dl className="mt-8 grid grid-cols-2 gap-y-6 border-y border-rule py-5 sm:grid-cols-4">
            <div>
              <dt className="text-sm text-ink-soft">Bugs truly fixed</dt>
              <dd className="text-4xl font-bold text-pass tabular-nums">{pct(m.hidden_test_pass_rate)}</dd>
              <dd className="text-xs text-ink-soft">patch passes the maintainers&apos; hidden tests</dd>
            </div>
            <div>
              <dt className="text-sm text-ink-soft">Fix precision</dt>
              <dd className="text-4xl font-bold tabular-nums">{pct(m.fix_precision)}</dd>
              <dd className="text-xs text-ink-soft">of fixes it claimed, how many were right</dd>
            </div>
            <div>
              <dt className="text-sm text-ink-soft">Proof agrees with real fix</dt>
              <dd className="text-4xl font-bold tabular-nums">{pct(m.proof_agreement_rate)}</dd>
              <dd className="text-xs text-ink-soft">its test passes on the maintainers&apos; fix</dd>
            </div>
            <div>
              <dt className="text-sm text-ink-soft">Real bugs graded</dt>
              <dd className="text-4xl font-bold tabular-nums">{m.cases_valid ?? 0}</dd>
              <dd className="text-xs text-ink-soft">of {m.cases_total ?? 0} mined; avg {m.avg_duration_s ?? "–"}s, {m.avg_tokens?.toLocaleString() ?? "–"} tokens</dd>
            </div>
          </dl>

          <div className="mt-8 grid gap-10 md:grid-cols-2">
            <div>
              <h2 className="mb-3 text-sm font-semibold">From flagged to truly fixed (% of graded bugs)</h2>
              <div className="h-64">
                <ResponsiveContainer>
                  <BarChart data={chart} margin={{ left: -16 }}>
                    <CartesianGrid vertical={false} stroke="#c9d2cc" />
                    <XAxis dataKey="name" tick={{ fontSize: 12, fill: "#4a5562" }} axisLine={false} tickLine={false} />
                    <YAxis domain={[0, 100]} tick={{ fontSize: 12, fill: "#4a5562" }} axisLine={false} tickLine={false} unit="%" />
                    <Tooltip formatter={(v) => `${Math.round(Number(v))}%`} cursor={{ fill: "#eef2ef" }} />
                    <Bar dataKey="value" fill="#1f7a4d" radius={[2, 2, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
            <div>
              <h2 className="mb-3 text-sm font-semibold">Finding the bug without hints</h2>
              <p className="mb-3 text-sm text-ink-soft">How often the real buggy function lands in the agent&apos;s risk ranking:</p>
              <dl className="grid grid-cols-4 gap-2 text-center">
                {Object.entries(m.localization ?? {}).map(([k, v]) => (
                  <div key={k} className="rounded border border-rule bg-sheet py-3">
                    <dd className="text-2xl font-semibold tabular-nums">{pct(v)}</dd>
                    <dt className="text-xs text-ink-soft">{k.replace("top", "top ")}</dt>
                  </div>
                ))}
              </dl>
            </div>
          </div>

          <Section title="Every graded bug">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="text-ink-soft">
                  <tr>
                    <th className="py-2 pr-4 font-medium">Fix commit</th>
                    <th className="py-2 pr-4 font-medium">Function</th>
                    <th className="py-2 pr-4 font-medium">Outcome</th>
                    <th className="py-2 font-medium">Rank</th>
                  </tr>
                </thead>
                <tbody>
                  {run.data?.cases.map((c) => (
                    <tr key={c.id} className="border-t border-rule align-top">
                      <td className="py-2 pr-4">
                        <a href={`${c.repo_url}/commit/${c.fix_sha}`} className="code underline-offset-2 hover:underline">
                          {c.repo_url.split("/").slice(-2).join("/")}@{c.fix_sha.slice(0, 7)}
                        </a>
                        <div className="text-xs text-ink-soft">{c.message.slice(0, 70)}</div>
                      </td>
                      <td className="code py-2 pr-4">{c.fixed_symbols.map((s) => s.split("::").pop()).join(", ")}</td>
                      <td className={`py-2 pr-4 ${c.outcome === "hidden_pass" ? "font-semibold text-pass" : c.outcome === "hidden_fail" ? "text-fail" : ""}`}>
                        {c.result.scan_id ? <Link href={`/scans/${c.result.scan_id}`} className="hover:underline">{OUTCOME_LABEL[c.outcome] ?? c.outcome}</Link> : OUTCOME_LABEL[c.outcome] ?? c.outcome}
                      </td>
                      <td className="py-2 tabular-nums text-ink-soft">{c.result.localization_rank ?? "–"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Section>
        </>
      )}
    </>
  );
}
