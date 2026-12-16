"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { use, useEffect, useRef, useState } from "react";
import { ErrorNote, FindingBadge, Loading, ScanBadge, Section, SeverityText } from "@/components/ui";
import { ACTIVE, api, duration, shortSymbol, type ScanEvent, type ScanStatus } from "@/lib/api";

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
  return (
    <ol className="mt-6 grid grid-cols-2 gap-px overflow-hidden rounded border border-rule bg-rule sm:grid-cols-6">
      {STAGES.map((s, i) => {
        const done = status === "done" || i < idx;
        const current = i === idx && status !== "done";
        return (
          <li key={s.key} className={`bg-sheet px-3 py-2.5 text-sm ${current ? "font-semibold" : ""}`} aria-current={current ? "step" : undefined}>
            <span className={`mr-1.5 tabular-nums ${done ? "text-pass" : current && !ended ? "text-ink" : "text-ink-faint"}`}>{i + 1}</span>
            <span className={done || current ? "text-ink" : "text-ink-faint"}>{s.label}</span>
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
      <div className="flex flex-wrap items-end justify-between gap-4 pt-10">
        <div>
          <a href={s.repo.url} className="text-sm text-ink-soft hover:text-ink">{s.repo.url.replace("https://", "")}</a>
          <h1 className="mt-1 text-3xl font-bold tracking-tight">{s.repo.owner}/{s.repo.name}</h1>
          <p className="mt-1 text-sm text-ink-soft">
            {s.commit_sha ? <>Commit <span className="code">{s.commit_sha.slice(0, 10)}</span>, </> : null}
            running time {duration(s.started_at, s.finished_at)}
            {s.tokens_used > 0 && <>, {s.tokens_used.toLocaleString()} tokens</>}
            {s.cost_usd > 0 && <>, ${s.cost_usd.toFixed(4)}</>}
          </p>
        </div>
        <div className="flex items-center gap-4">
          <ScanBadge status={s.status} />
          {active && (
            <button onClick={() => cancel.mutate()} className="rounded border border-rule px-3 py-1.5 text-sm hover:border-ink">
              Cancel scan
            </button>
          )}
        </div>
      </div>
      <Stages status={s.status} />
      {s.error && <div className="mt-4"><ErrorNote message={s.error} /></div>}
      {st.review?.stopped_reason && <p className="mt-4 text-sm text-maybe">Stopped early: {st.review.stopped_reason}</p>}

      <dl className="mt-6 grid grid-cols-2 gap-4 text-sm sm:grid-cols-5">
        <div><dt className="text-ink-soft">Source files</dt><dd className="text-xl font-semibold tabular-nums">{st.files?.source ?? "–"}</dd></div>
        <div><dt className="text-ink-soft">Functions mapped</dt><dd className="text-xl font-semibold tabular-nums">{st.index?.functions?.toLocaleString() ?? "–"}</dd></div>
        <div><dt className="text-ink-soft">Static warnings</dt><dd className="text-xl font-semibold tabular-nums">{st.index?.static_issues ?? "–"}</dd></div>
        <div>
          <dt className="text-ink-soft">Repo&apos;s own tests</dt>
          <dd className="text-xl font-semibold tabular-nums">{base ? `${base.passed.toLocaleString()} pass` : st.environment?.setup?.ok === false ? "not runnable" : "–"}</dd>
        </div>
        <div><dt className="text-ink-soft">Reviewed</dt><dd className="text-xl font-semibold tabular-nums">{st.review?.targets_reviewed ?? 0} / {st.targets?.length ?? s.max_functions}</dd></div>
      </dl>

      <Section title="Findings" aside={<span className="text-sm text-ink-soft">Disproven issues are hidden</span>}>
        {findings.data?.length === 0 && (
          <p className="py-4 text-sm text-ink-soft">{active ? "Nothing yet. Findings appear here as soon as each one is checked." : "No defects found in the reviewed functions."}</p>
        )}
        <ul className="divide-y divide-rule">
          {findings.data?.map((f) => (
            <li key={f.id}>
              <Link href={`/findings/${f.id}`} className="grid gap-1 py-3 hover:bg-sheet sm:grid-cols-[110px_1fr_90px] sm:items-baseline sm:gap-4">
                <FindingBadge status={f.status} />
                <div>
                  <div className="font-medium">{f.title}</div>
                  <div className="code mt-0.5 text-ink-soft">{f.file}:{f.start_line} · {f.symbol}</div>
                </div>
                <SeverityText severity={f.severity} />
              </Link>
            </li>
          ))}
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
