"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Fragment, useEffect, useRef, useState, type FormEvent } from "react";
import { ScanBadge, ErrorNote, Loading } from "@/components/ui";
import { Headline, Odometer, ProofCard, ScanTracker, TiltStack } from "@/components/motion";
import { ACTIVE, api, duration, timeAgo, type ScanSummary } from "@/lib/api";

function ScanForm() {
  const qc = useQueryClient();
  const [url, setUrl] = useState("");
  const [max, setMax] = useState(20);
  const [tracking, setTracking] = useState<string | null>(null);
  const create = useMutation({
    mutationFn: () => api.createScan({ repo_url: url.trim(), max_functions: max }),
    onSuccess: (scan) => {
      setTracking(scan.id);
      qc.invalidateQueries({ queryKey: ["scans"] });
    },
  });
  const tracked = useQuery({ queryKey: ["scan", tracking], queryFn: () => api.scan(tracking!), enabled: false });
  const running = !!tracking && (!tracked.data || ACTIVE.includes(tracked.data.status));
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (url.trim()) create.mutate();
  };
  return (
    <form onSubmit={submit} className="fade-up mt-8 max-w-[38rem]" style={{ animationDelay: "250ms" }}>
      <label htmlFor="repo" className="text-sm font-medium">Public GitHub repository or issue link (Python)</label>
      <div className="mt-1.5 flex gap-2">
        <input
          id="repo"
          type="url"
          required
          placeholder="https://github.com/owner/repo or …/issues/123"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          className="min-w-0 flex-1 rounded-md border border-rule bg-sheet px-4 py-3 text-[15px] placeholder:text-ink-faint focus:border-ink focus:outline-none md:text-base"
        />
        <button
          type="submit"
          disabled={create.isPending || running}
          className="inline-flex items-center gap-2 rounded-md bg-ink px-5 py-3 text-[15px] md:text-base font-semibold whitespace-nowrap text-sheet transition hover:-translate-y-px hover:bg-ink-soft active:translate-y-0 active:scale-[0.97] disabled:cursor-default disabled:hover:translate-y-0 disabled:hover:bg-ink"
        >
          {(create.isPending || running) && <span className="spin-sm" aria-hidden />}
          {create.isPending ? "Starting…" : running ? "Scanning" : "Start scan"}
        </button>
      </div>
      {tracking ? (
        <div className="mt-4 min-h-[5.5rem]"><ScanTracker id={tracking} onClose={() => setTracking(null)} /></div>
      ) : (<>
      <p className="mt-2 text-sm text-ink-soft">
        Paste an issue link to fix that specific bug: the agent reads the issue, reproduces it with a test,
        then fixes and verifies it.
      </p>
      <label className="mt-3 flex items-center gap-3 text-sm text-ink-soft">
        Functions to review deeply
        <input
          type="number"
          min={1}
          max={30}
          value={max}
          onChange={(e) => setMax(Math.max(1, Math.min(30, Number(e.target.value) || 1)))}
          className="w-16 rounded border border-rule bg-sheet px-2 py-1 text-ink"
        />
      </label>
      </>)}
      {create.isError && <div className="mt-3"><ErrorNote message={create.error.message} /></div>}
    </form>
  );
}

export default function Home() {
  const stats = useQuery({ queryKey: ["stats"], queryFn: api.stats });
  const scans = useQuery({
    queryKey: ["scans"],
    queryFn: () => api.scans(30),
    refetchInterval: (q) => (q.state.data?.some((s) => ACTIVE.includes(s.status)) ? 4000 : false),
  });
  const f = stats.data?.findings ?? {};
  const qc = useQueryClient();
  const [openRow, setOpenRow] = useState<string | null>(null);
  const [flash, setFlash] = useState<string[]>([]);
  const [pulse, setPulse] = useState({ id: "", n: 0 });
  const scansRef = useRef<HTMLElement>(null);
  const [rowsSeen, setRowsSeen] = useState(false);
  useEffect(() => {
    const el = scansRef.current;
    if (!el || rowsSeen) return;
    const io = new IntersectionObserver(([e]) => e.isIntersecting && setRowsSeen(true), { threshold: 0.2 });
    io.observe(el);
    return () => io.disconnect();
  }, [rowsSeen]);
  const prev = useRef<Record<string, string>>({});
  // A scan that finishes while the page is open flashes green, and the numbers roll up.
  useEffect(() => {
    if (!scans.data) return;
    const finished = scans.data.filter((s) => prev.current[s.id] && ACTIVE.includes(prev.current[s.id] as never) && !ACTIVE.includes(s.status));
    prev.current = Object.fromEntries(scans.data.map((s) => [s.id, s.status]));
    if (finished.length) {
      qc.invalidateQueries({ queryKey: ["stats"] });
      const ids = finished.map((s) => s.id);
      setFlash((f) => [...f, ...ids]);
      window.setTimeout(() => setFlash((f) => f.filter((x) => !ids.includes(x))), 2600);
    }
  }, [scans.data, qc]);
  // "see it in Recent scans" under the tracker: flash that row again once the page has scrolled to it.
  useEffect(() => {
    const on = (e: Event) => {
      const id = (e as CustomEvent<string>).detail;
      window.setTimeout(() => setPulse((p) => ({ id, n: p.n + 1 })), 450);
    };
    window.addEventListener("cv:highlight", on);
    return () => window.removeEventListener("cv:highlight", on);
  }, []);

  return (
    // Two screens: the hero fills the first, results and recent scans fill the second.
    <div>
      <section className="relative flex flex-col justify-center py-10 lg:min-h-[calc(100dvh-4rem)] lg:py-12">
      <div className="mx-auto grid w-full max-w-[1320px] grid-cols-[minmax(0,1fr)] gap-10 lg:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)] lg:items-center lg:gap-16 xl:gap-24">
        <div>
          <Headline />
          <p className="fade-up mt-5 max-w-[46ch] text-[15px] leading-relaxed text-ink-soft md:text-[17px] xl:text-[18px]" style={{ animationDelay: "180ms" }}>
            CodeVerify Agent scans a Python repository, picks its riskiest functions, and reports a bug only when it can
            write a test that fails on the current code. Every fix must make that test pass without breaking the
            repo&apos;s own tests.
          </p>
          <ScanForm />
        </div>
        <TiltStack><ProofCard /></TiltStack>
      </div>
      <a href="#scans" className="cue-in mx-auto mt-12 hidden items-center gap-2 text-sm text-ink-soft hover:text-ink lg:absolute lg:inset-x-0 lg:bottom-6 lg:mt-0 lg:flex lg:w-fit">
        See results and recent scans <span className="cue-arrow" aria-hidden>↓</span>
      </a>
      </section>

      <section id="scans" ref={scansRef} className="flex scroll-mt-16 flex-col pt-6 pb-4 lg:h-[calc(100dvh-7rem)] lg:min-h-[34rem] lg:pt-10">
      <div className="mx-auto flex min-h-0 w-full max-w-[1320px] flex-1 flex-col">
      <h2 className="text-2xl font-semibold tracking-tight md:text-[28px]">Results so far</h2>

      {stats.data && stats.data.scans > 0 && (
        <dl className="mt-4 grid grid-cols-2 gap-x-6 gap-y-5 border-y border-rule py-4 text-sm lg:grid-cols-4">
          {[
            { label: "Fixes verified by tests", value: f.fixed ?? 0, cls: "text-pass", hint: "A test failed on the old code, passed 3 of 3 runs with the fix, and none of the repo's own tests broke." },
            { label: "Bugs proven, not yet fixed", value: f.proven ?? 0, cls: (f.proven ?? 0) > 0 ? "text-fail" : "text-ink-faint", hint: "A test fails on the current code, but no fix has passed every check yet." },
            { label: "Functions reviewed", value: stats.data.functions_reviewed, cls: "", hint: "Functions the agent read closely after ranking which ones were most likely to be buggy." },
            { label: "Repositories scanned", value: stats.data.repos, cls: "", hint: "Different GitHub repositories with at least one finished scan." },
          ].map((it, i) => (
            <div key={it.label} className="stat-in group relative flex min-w-0 flex-col hover:z-30 focus-within:z-30" style={{ animationDelay: `${300 + i * 70}ms` }} tabIndex={0}>
              <dt className="cursor-help text-ink-soft">
                {it.label.split(" ").slice(0, -1).join(" ")}{" "}
                <span className="whitespace-nowrap">{it.label.split(" ").at(-1)}{"\u00a0"}
                <svg viewBox="0 0 16 16" width="13" height="13" className="inline-block shrink-0 align-[-2px] text-ink-faint transition-colors group-hover:text-ink" aria-hidden>
                  <circle cx="8" cy="8" r="6.6" fill="none" stroke="currentColor" strokeWidth="1.3" />
                  <circle cx="8" cy="5.1" r="0.95" fill="currentColor" />
                  <path d="M8 7.4v4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
                </svg>
                </span>
              </dt>
              <div role="tooltip" className={`stat-tip pointer-events-none absolute top-full z-20 mt-2 w-[min(19rem,86vw)] ${i === 3 ? "right-0" : i === 1 ? "right-0 lg:right-auto lg:left-0" : "left-0"} rounded-lg border border-rule bg-white px-3 py-2 text-ink-soft shadow-[0_12px_30px_-12px_rgb(27_36_48/0.3)]`} style={{ fontSize: "8px", lineHeight: 1.5 }}>{it.hint}</div>
              <Odometer value={it.value} className={`mt-auto pt-1 ${it.cls}`} />
            </div>
          ))}
        </dl>
      )}

      <div className="mt-6 flex min-h-0 flex-1 flex-col">
        <div className="mb-2 flex items-baseline justify-between gap-4 border-b border-rule pb-2">
          <h2 className="text-lg font-semibold">Recent scans</h2>
          {!!scans.data?.length && <span className="text-xs text-ink-faint">{scans.data.length} shown</span>}
        </div>
        {scans.isLoading && <Loading what="scans" />}
        {scans.isError && <ErrorNote message={`Cannot reach the API: ${scans.error.message}`} />}
        {scans.data?.length === 0 && <p className="py-6 text-sm text-ink-soft">No scans yet. Paste a repository URL above to run the first one.</p>}
        {!!scans.data?.length && (
          <div className="scroll-thin max-h-[26rem] min-h-[11rem] overflow-auto lg:max-h-none lg:flex-1">
            <table className="w-full min-w-[520px] text-left text-sm">
              <thead className="sticky top-0 z-10 bg-paper text-ink-soft">
                <tr>
                  <th className="py-2 pr-4 pl-3 font-medium">Repository</th>
                  <th className="py-2 pr-4 font-medium">Status</th>
                  <th className="py-2 pr-4 text-right font-medium">Fixed</th>
                  <th className="py-2 pr-4 text-right font-medium">Proven</th>
                  <th className="py-2 pr-2 text-right font-medium">Started</th>
                  <th className="w-16" aria-label="Open" />
                </tr>
              </thead>
              <tbody>
                {scans.data.map((s, i) => (
                  <ScanRow key={s.id} s={s} i={i} seen={rowsSeen} open={openRow === s.id} flash={flash.includes(s.id)} pulse={pulse.id === s.id ? pulse.n : 0}
                           onToggle={() => setOpenRow(openRow === s.id ? null : s.id)} />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      </div>
      </section>
    </div>
  );
}

function ScanRow({ s, i, seen, open, flash, pulse, onToggle }: { s: ScanSummary; i: number; seen: boolean; open: boolean; flash: boolean; pulse: number; onToggle: () => void }) {
  const router = useRouter();
  const tr = useRef<HTMLTableRowElement>(null);
  // replay the green flash on request (restart the CSS animation)
  useEffect(() => {
    const el = tr.current;
    if (!pulse || !el) return;
    el.classList.remove("row-pulse");
    void el.offsetWidth;
    el.classList.add("row-pulse");
    const id = window.setTimeout(() => el.classList.remove("row-pulse"), 2600);
    return () => clearTimeout(id);
  }, [pulse]);
  const fixed = s.counts.fixed ?? 0, proven = s.counts.proven ?? 0;
  return (
    <Fragment>
      <tr ref={tr} onClick={onToggle} aria-expanded={open}
          className={`row-in scan-row group cursor-pointer border-t border-rule ${open ? "is-open" : ""} ${flash ? "row-flash" : ""}`}
          style={{ animationDelay: `${Math.min(i, 10) * 45 + 350}ms` }}>
        <td className="py-2.5 pr-4 pl-3 whitespace-nowrap">
          {(fixed > 0 || proven > 0) && (
            <span className={`fp-mark mr-2.5 ${seen ? "is-on" : ""}`} style={{ ["--d" as string]: `${Math.min(i, 12) * 60 + 300}ms` } as React.CSSProperties}
                  title={fixed > 0 ? "A test failed on the old code, then passed with the fix" : "A test fails on the current code; not fixed yet"} aria-hidden>
              <i className="fp-red" />{fixed > 0 && <><i className="fp-arrow" /><i className="fp-green" /></>}
            </span>
          )}
          <Link href={`/scans/${s.id}`} onClick={(e) => e.stopPropagation()} className="font-medium underline-offset-2 hover:underline">
            {s.repo.owner}/{s.repo.name}
          </Link>
          {s.issue_number != null && <span className="code ml-2 text-[12px] text-ink-faint">#{s.issue_number}</span>}
        </td>
        <td className="py-2.5 pr-4"><ScanBadge status={s.status} /></td>
        <td className={`py-2.5 pr-4 text-right tabular-nums ${fixed > 0 ? "font-semibold text-pass" : "text-ink-faint"}`}><span key={fixed} className={flash ? "pop-in inline-block" : ""}>{fixed}</span></td>
        <td className={`py-2.5 pr-4 text-right tabular-nums ${proven > 0 ? "font-semibold text-fail" : "text-ink-faint"}`}>{proven}</td>
        <td className="py-2.5 pr-2 text-right whitespace-nowrap text-ink-soft">{timeAgo(s.created_at)}</td>
        <td className="py-2.5 pr-3 text-right text-[12.5px] font-semibold whitespace-nowrap text-pass">
          <span className="row-open">{open ? "Close" : "Open"} {open ? "↑" : "→"}</span>
        </td>
      </tr>
      <tr className="row-detail">
        <td colSpan={6} className="p-0">
          <div className={`grid transition-[grid-template-rows] duration-300 ease-out ${open ? "grid-rows-[1fr]" : "grid-rows-[0fr]"}`}>
            <div className="overflow-hidden">
              {open && <RowProof scanId={s.id} />}
              <div className="grid grid-cols-2 items-center gap-4 border-t border-rule bg-sheet px-4 py-2.5 text-[12px] text-ink-soft sm:grid-cols-4">
                <div>Fixes verified by tests<b className="mt-0.5 block text-[13px] font-semibold text-pass">{fixed}</b></div>
                <div>Bugs proven, not fixed<b className={`mt-0.5 block text-[13px] font-semibold ${proven > 0 ? "text-fail" : "text-ink-faint"}`}>{proven}</b></div>
                <div>Took<b className="mt-0.5 block text-[13px] font-semibold text-ink">{duration(s.started_at, s.finished_at)}</b></div>
                <div className="flex items-end sm:justify-end">
                  <button type="button" onClick={() => router.push(`/scans/${s.id}`)} className="rounded bg-ink px-2.5 py-1 text-[12px] font-semibold text-sheet transition hover:bg-ink-soft">
                    Open full report →
                  </button>
                </div>
              </div>
            </div>
          </div>
        </td>
      </tr>
    </Fragment>
  );
}

/** The bug this scan fixed (or proved), in one line; the full proof is on the report page. */
function RowProof({ scanId }: { scanId: string }) {
  const list = useQuery({ queryKey: ["findings", scanId], queryFn: () => api.findings(scanId) });
  const d = list.data?.find((x) => x.status === "fixed") ?? list.data?.find((x) => x.status === "proven");
  if (!d) return null;
  return (
    <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 border-t border-rule bg-sheet px-4 py-2.5">
      <span className="text-[12.5px] font-semibold">{d.title}</span>
      <span className="code text-ink-faint" style={{ fontSize: "11.5px" }}>{d.file} · {d.symbol.split("::").pop()}()</span>
    </div>
  );
}
