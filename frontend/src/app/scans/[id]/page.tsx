"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { use, useEffect, useRef, useState } from "react";
import { ErrorNote, FindingBadge, Loading, ScanBadge, Section } from "@/components/ui";
import { ACTIVE, api, duration, shortSymbol, type FindingSummary, type ScanEvent, type ScanStatus } from "@/lib/api";

const STAGES: { key: ScanStatus; label: string }[] = [
  { key: "cloning", label: "Clone" },
  { key: "setting_up", label: "Install and run tests" },
  { key: "indexing", label: "Map code" },
  { key: "ranking", label: "Rank risk" },
  { key: "reviewing", label: "Prove and fix" },
  { key: "done", label: "Report" },
];

function Stages({ status }: { status: ScanStatus }) {
  const idx = status === "queued" ? -1 : STAGES.findIndex((s) => s.key === status);
  const ended = status === "failed" || status === "cancelled";
  const doneAll = status === "done";
  const reached = doneAll ? STAGES.length - 1 : Math.max(0, idx);
  return (
    <ol className="relative mt-6 grid grid-cols-6 rounded-xl border border-rule bg-sheet px-4 pt-5 pb-4">
      <span aria-hidden className="absolute top-[34px] right-[calc(100%/12)] left-[calc(100%/12)] h-0.5 bg-rule" />
      <span aria-hidden className={`absolute top-[34px] left-[calc(100%/12)] h-0.5 transition-[width] duration-700 ${ended ? "bg-fail/60" : "bg-pass"}`}
            style={{ width: `calc((100% - 100%/6) * ${reached / (STAGES.length - 1)})` }} />
      {STAGES.map((s, i) => {
        const done = doneAll || i < idx;
        const current = i === idx && !doneAll;
        const failed = ended && i === Math.max(0, idx);
        return (
          <li key={s.key} className="relative flex flex-col items-center gap-2 text-center" aria-current={current ? "step" : undefined}>
            <span className={`relative grid size-7 place-items-center rounded-full border-2 text-xs font-semibold transition-colors ${
              failed ? "border-fail bg-fail text-white" : done ? "border-pass bg-pass text-white" : current ? "border-ink bg-sheet text-ink" : "border-rule bg-sheet text-ink-faint"}`}>
              {failed ? "✕" : done ? "✓" : i + 1}
              {current && !ended && <span className="pulse-ring" aria-hidden />}
            </span>
            <span className={`text-[12px] leading-tight ${done || current ? "text-ink" : "text-ink-faint"} ${current ? "font-semibold" : ""}`}>{s.label}</span>
          </li>
        );
      })}
    </ol>
  );
}

function useLiveEvents(id: string, active: boolean) {
  const qc = useQueryClient();
  const [events, setEvents] = useState<ScanEvent[]>([]);
  const last = useRef(0);
  const initial = useQuery({ queryKey: ["events", id], queryFn: () => api.events(id) });
  useEffect(() => {
    if (initial.data) {
      setEvents(initial.data);
      last.current = initial.data.at(-1)?.id ?? 0;
    }
  }, [initial.data]);
  useEffect(() => {
    if (!active || !initial.data) return;
    const es = new EventSource(api.streamUrl(id, last.current));
    es.addEventListener("progress", (e) => {
      const ev = JSON.parse((e as MessageEvent).data) as ScanEvent;
      if (ev.id <= last.current) return;
      last.current = ev.id;
      setEvents((prev) => [...prev, ev]);
      if (ev.message.match(/^(FIXED|UNVERIFIED|PROVEN|SUGGESTION|REJECTED):/)) qc.invalidateQueries({ queryKey: ["findings", id] });
    });
    es.addEventListener("status", () => qc.invalidateQueries({ queryKey: ["scan", id] }));
    es.onerror = () => es.close();
    return () => es.close();
  }, [id, active, initial.data, qc]);
  return events;
}

export default function ScanPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const qc = useQueryClient();
  const scan = useQuery({
    queryKey: ["scan", id],
    queryFn: () => api.scan(id),
    refetchInterval: (q) => (q.state.data && ACTIVE.includes(q.state.data.status) ? 5000 : false),
  });
  const active = !!scan.data && ACTIVE.includes(scan.data.status);
  const findings = useQuery({ queryKey: ["findings", id], queryFn: () => api.findings(id), refetchInterval: active ? 8000 : false });
  const events = useLiveEvents(id, active);
  const cancel = useMutation({ mutationFn: () => api.cancelScan(id), onSuccess: () => qc.invalidateQueries({ queryKey: ["scan", id] }) });
  const [showLog, setShowLog] = useState(true);

  if (scan.isLoading) return <Loading what="scan" />;
  if (scan.isError || !scan.data) return <div className="pt-10"><ErrorNote message={scan.error?.message ?? "Scan not found"} /></div>;
  const s = scan.data;
  const st = s.stats;
  const base = st.environment?.baseline;

  return (
    <>
      <Link href="/" className="group mt-8 inline-flex items-center gap-1.5 text-sm text-ink-soft hover:text-ink">
        <span className="transition-transform group-hover:-translate-x-0.5">&larr;</span> All scans
      </Link>
      <div className="mt-4 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl font-bold tracking-tight md:text-[28px]">
            <a href={s.repo.url} target="_blank" rel="noreferrer" className="group inline-flex items-baseline gap-2 hover:text-ink-soft">
              {s.repo.owner}/{s.repo.name}<span className="text-base text-ink-faint transition-transform group-hover:translate-x-0.5 group-hover:-translate-y-0.5">↗</span>
            </a>
          </h1>
          {st.issue && (
            <p className="mt-1.5 text-[14px] text-ink-soft">
              Fixing{" "}
              <a href={st.issue.url} target="_blank" rel="noreferrer" className="font-semibold text-ink underline-offset-2 hover:underline">
                issue #{st.issue.number ?? st.issue.url.split("/").pop()}
              </a>
              {st.issue.title ? <>: {st.issue.title}</> : null}
            </p>
          )}
          <div className="mt-3 flex flex-wrap items-center gap-2 text-[12px] text-ink-soft">
            <span className="rounded-full border border-rule bg-sheet px-2.5 py-0.5">Took {duration(s.started_at, s.finished_at)}</span>
            {s.commit_sha && <span className="code rounded-full border border-rule bg-sheet px-2.5 py-0.5">commit {s.commit_sha.slice(0, 7)}</span>}
            {s.tokens_used > 0 && <span className="rounded-full border border-rule bg-sheet px-2.5 py-0.5">{s.tokens_used.toLocaleString()} tokens</span>}
            {s.cost_usd > 0 && <span className="rounded-full border border-rule bg-sheet px-2.5 py-0.5">${s.cost_usd.toFixed(4)}</span>}
          </div>
        </div>
        <div className="flex items-center gap-3">
          <span className={`inline-flex items-center rounded-full px-3 py-1 ${s.status === "done" ? "bg-pass-wash" : s.status === "failed" ? "bg-fail-wash" : "bg-sheet border border-rule"}`}>
            <ScanBadge status={s.status} />
          </span>
          {active && (
            <button onClick={() => cancel.mutate()} className="rounded-md border border-rule px-3 py-1.5 text-sm transition hover:border-ink">
              Cancel scan
            </button>
          )}
        </div>
      </div>
      <Stages status={s.status} />
      {s.error && <div className="mt-4"><ErrorNote message={s.error} /></div>}
      {st.review?.stopped_reason && <p className="mt-4 text-sm text-maybe">Stopped early: {st.review.stopped_reason}</p>}

      <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        {[
          { k: "Source files", v: st.files?.source ?? "–", hint: "Python files the agent indexed" },
          { k: "Functions mapped", v: st.index?.functions?.toLocaleString() ?? "–", hint: "functions in the code map" },
          { k: "Static warnings", v: st.index?.static_issues ?? "–", hint: "lint hints used for ranking" },
          { k: "Repo's own tests", v: base ? `${base.passed.toLocaleString()} pass` : st.environment?.setup?.ok === false ? "not runnable" : "–", hint: base ? `ran in ${Math.round(base.duration_s)}s` : "the safety net for every fix" },
        ].map((x) => (
          <div key={x.k} className="rounded-xl border border-rule bg-sheet px-4 py-3">
            <dt className="text-[12px] text-ink-soft">{x.k}</dt>
            <dd className="mt-0.5 text-lg font-semibold tabular-nums">{x.v}</dd>
            <dd className="text-[11.5px] text-ink-faint">{x.hint}</dd>
          </div>
        ))}
        <div className="col-span-2 rounded-xl border border-rule bg-sheet px-4 py-3 sm:col-span-1">
          <dt className="text-[12px] text-ink-soft">Reviewed</dt>
          <dd className="mt-0.5 text-lg font-semibold tabular-nums">{st.review?.targets_reviewed ?? 0} <span className="text-ink-faint">/ {st.targets?.length ?? s.max_functions}</span></dd>
          <dd className="mt-1.5 h-1 overflow-hidden rounded-full bg-rule">
            <span className="block h-full rounded-full bg-pass transition-[width] duration-700"
                  style={{ width: `${Math.min(100, ((st.review?.targets_reviewed ?? 0) / Math.max(1, st.targets?.length ?? s.max_functions)) * 100)}%` }} />
          </dd>
        </div>
      </dl>

      <Section title="Findings" aside={<span className="text-sm text-ink-faint">Disproven issues are hidden</span>}>
        {findings.data?.length === 0 && (
          <p className="py-4 text-sm text-ink-soft">{active ? "Nothing yet. Findings appear here as soon as each one is checked." : "No defects found in the reviewed functions."}</p>
        )}
        <ul className="space-y-3">
          {findings.data?.map((f, i) => <FindingCard key={f.id} f={f} i={i} />)}
        </ul>
      </Section>

      {!!st.targets?.length && (
        <Section title="Why these functions were chosen">
          <ol className="space-y-2 text-sm">
            {st.targets.slice(0, 15).map((t, i) => (
              <li key={t.key} className="grid grid-cols-[28px_1fr] gap-2">
                <span className="text-ink-faint tabular-nums">{i + 1}</span>
                <div>
                  <span className="code">{shortSymbol(t.key)}</span>
                  <span className="text-ink-faint"> in {t.key.split("::")[0]}</span>
                  <div className="text-ink-soft">{t.reasons.join("; ")}</div>
                </div>
              </li>
            ))}
          </ol>
        </Section>
      )}

      <Section
        title="Activity"
        aside={<button onClick={() => setShowLog((v) => !v)} className="text-sm text-ink-soft hover:text-ink">{showLog ? "Hide" : "Show"}</button>}
      >
        {showLog && (
          <ol className="code max-h-[420px] space-y-0.5 overflow-auto rounded border border-rule bg-sheet p-3" aria-live="polite">
            {events.map((e) => (
              <li key={e.id} className={e.level === "error" ? "text-fail" : e.level === "warning" ? "text-maybe" : ""}>
                <span className="text-ink-faint">{new Date(e.ts).toLocaleTimeString()} </span>
                {e.message}
              </li>
            ))}
          </ol>
        )}
      </Section>
    </>
  );
}

const PROOF_LINE: Record<string, { text: string; cls: string }> = {
  fixed: { text: "Test failed on the old code · passes 3/3 with the fix", cls: "text-pass" },
  unverified: { text: "Fix passes the new test · regressions not fully checked", cls: "text-maybe" },
  proven: { text: "Test fails on the current code · no verified fix yet", cls: "text-fail" },
  suggestion: { text: "Not proven by a test", cls: "text-maybe" },
  rejected: { text: "The agent's own test showed the code is correct", cls: "text-ink-faint" },
};

const SEVERITY_PILL: Record<string, string> = {
  critical: "bg-fail text-white",
  high: "bg-fail-wash text-fail",
  medium: "bg-maybe-wash text-maybe",
  low: "bg-paper text-ink-soft",
};

function FindingCard({ f, i }: { f: FindingSummary; i: number }) {
  const proof = PROOF_LINE[f.status] ?? PROOF_LINE.suggestion;
  const accent = f.status === "fixed" ? "before:bg-pass" : f.status === "proven" ? "before:bg-fail" : "before:bg-maybe";
  return (
    <li className="fade-up" style={{ animationDelay: `${Math.min(i, 8) * 60}ms` }}>
      <Link href={`/findings/${f.id}`}
            className={`group relative flex flex-col gap-3 overflow-hidden rounded-xl border border-rule bg-sheet px-5 py-4 transition duration-200 before:absolute before:inset-y-0 before:left-0 before:w-1 ${accent} hover:-translate-y-0.5 hover:border-ink/20 hover:shadow-[0_14px_34px_-20px_rgb(27_36_48/0.35)] sm:flex-row sm:items-center sm:gap-6`}>
        <div className="flex shrink-0 items-center gap-3 sm:w-24 sm:flex-col sm:items-start sm:gap-2">
          <FindingBadge status={f.status} />
          <span className="flex items-center gap-1" aria-hidden>
            <i className="block size-2 rounded-full bg-fail" />
            {(f.status === "fixed" || f.status === "unverified") && (<><i className="block h-px w-3 bg-rule" /><i className={`block size-2 rounded-full ${f.status === "fixed" ? "bg-pass" : "bg-maybe"}`} /></>)}
          </span>
        </div>
        <div className="min-w-0 flex-1">
          <h3 className="text-[16px] leading-snug font-semibold text-ink">{f.title}</h3>
          <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px]">
            <span className="code truncate text-ink-soft">{f.file}<span className="text-ink-faint">:{f.start_line}</span></span>
            <span className="code rounded bg-paper px-1.5 py-0.5 text-[12px] text-ink">{shortSymbol(f.symbol)}()</span>
          </div>
          <p className={`mt-2 text-[13px] font-medium ${proof.cls}`}>{proof.text}</p>
        </div>
        <div className="flex shrink-0 items-center justify-between gap-4 sm:flex-col sm:items-end sm:gap-3">
          <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold capitalize ${SEVERITY_PILL[f.severity] ?? SEVERITY_PILL.low}`}>{f.severity}</span>
          <span className="text-[13px] font-semibold text-ink-soft transition group-hover:text-ink">
            View proof <span className="inline-block transition-transform group-hover:translate-x-1">→</span>
          </span>
        </div>
      </Link>
    </li>
  );
}
