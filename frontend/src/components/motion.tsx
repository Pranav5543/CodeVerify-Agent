"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ACTIVE, api, type ScanDetail } from "@/lib/api";

/* ------------------------------------------------------------------ shared helpers */

export function useReducedMotion() {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const m = window.matchMedia("(prefers-reduced-motion: reduce)");
    setReduced(m.matches);
    const on = () => setReduced(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return reduced;
}

/** Runs `steps` (ms from mount) once and returns how many have fired. */
function useTimeline(steps: number[], skip: boolean) {
  const [step, setStep] = useState(0);
  useEffect(() => {
    if (skip) {
      setStep(steps.length);
      return;
    }
    const ids = steps.map((ms, i) => window.setTimeout(() => setStep((s) => Math.max(s, i + 1)), ms));
    return () => ids.forEach(clearTimeout);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [skip]);
  return step;
}

const ease = (x: number) => (x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);

/* ------------------------------------------------------------------ 5. headline that gets debugged */

const HEADLINE = "Bugs, proven.";

function wavePath(amp: number, phase: number, draw: number) {
  let d = "";
  for (let i = 0; i <= 80; i++) {
    const x = 2 + 296 * draw * (i / 80);
    d += `${i ? "L" : "M"}${x.toFixed(1)} ${(8 + amp * Math.sin((x / 13) * Math.PI + phase)).toFixed(2)}`;
  }
  return d;
}

export function Headline() {
  const reduced = useReducedMotion();
  // 0 typing · 1 squiggle · 2 error tip · 3 fixing · 4 fixed line · 5 verified tip · 6 tip closed · 7 caret gone
  const step = useTimeline([1300, 2000, 3300, 4300, 5100, 6600, 7200], reduced);
  const path = useRef<SVGPathElement>(null);

  // squiggle: draws in, wiggles, then straightens into a green line
  useEffect(() => {
    const el = path.current;
    if (!el) return;
    if (reduced) {
      el.setAttribute("d", wavePath(0, 0, 1));
      el.style.stroke = "var(--color-pass)";
      return;
    }
    let raf = 0;
    const t0 = performance.now();
    const tick = (now: number) => {
      const t = (now - t0) / 1000;
      const draw = Math.min(1, Math.max(0, (t - 1.3) / 0.6));
      const fix = ease(Math.min(1, Math.max(0, (t - 4.3) / 0.8)));
      if (draw > 0) el.setAttribute("d", wavePath(3 * (1 - fix), t * 3 * (1 - fix), 1 - Math.pow(1 - draw, 3)));
      const r = Math.round(194 + (31 - 194) * fix), g = Math.round(54 + (122 - 54) * fix), b = Math.round(43 + (77 - 43) * fix);
      el.style.stroke = `rgb(${r},${g},${b})`;
      el.style.strokeWidth = String(3.2 + fix);
      if (t < 5.3) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [reduced]);

  const bugRed = step >= 1 && step < 4;
  const tipOpen = step >= 2 && step < 6;

  return (
    <div className="relative">
      <h1 className="text-[38px] leading-[1.02] min-[360px]:text-[44px] font-bold tracking-[-0.035em] whitespace-nowrap sm:text-[54px] lg:text-[60px] xl:text-[72px]"
          aria-label={HEADLINE}>
        <span aria-hidden className={`relative inline-block transition-colors duration-300 ${bugRed ? "text-fail" : ""} ${step === 1 ? "shake-once" : ""}`}>
          {[..."Bugs,"].map((c, i) => (
            <span key={i} className="type-ch" style={{ animationDelay: `${150 + i * 70}ms` }}>{c}</span>
          ))}
          <svg className="pointer-events-none absolute left-0 top-full -mt-1 h-[0.2em] w-[calc(100%-0.25em)] overflow-visible" viewBox="0 0 300 16" preserveAspectRatio="none" aria-hidden>
            <path ref={path} fill="none" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </span>
        <span aria-hidden>
          {[..." proven."].map((c, i) => (
            <span key={i} className="type-ch" style={{ animationDelay: `${150 + (i + 5) * 70}ms` }}>{c === " " ? "\u00a0" : c}</span>
          ))}
        </span>
        {!reduced && <span aria-hidden className={`type-caret ${step >= 7 ? "opacity-0" : ""}`} />}
      </h1>

      {!reduced && (
        <div role="status" aria-live="polite"
             className={`absolute left-0 top-full z-20 mt-3 w-max max-w-[90vw] origin-top-left overflow-hidden rounded-lg border border-rule bg-white text-[13px] shadow-[0_12px_30px_rgb(27_36_48/0.13),0_2px_6px_rgb(27_36_48/0.06)] transition-all duration-300 ${tipOpen ? "scale-100 opacity-100" : "pointer-events-none -translate-y-1 scale-[0.97] opacity-0"}`}>
          {step < 3 ? (
            <>
              <div className="flex gap-2.5 px-3 py-2.5">
                <span className="grid size-[19px] shrink-0 place-items-center rounded-full bg-fail text-[11px] font-bold text-white">✕</span>
                <div>
                  <div className="font-semibold">test_headline failed</div>
                  <div className="code mt-0.5 text-[11.5px] whitespace-nowrap text-ink-soft">ZeroDivisionError: division by zero</div>
                </div>
              </div>
              <div className="flex items-center justify-between gap-4 border-t border-rule bg-sheet px-3 py-1.5">
                <span className="text-[12px] text-ink-faint">CodeVerify Agent</span>
                <span className={`rounded bg-ink px-2.5 py-1 text-[12px] font-semibold text-white transition-transform ${step === 2 ? "press-late" : ""}`}>Fix with agent</span>
              </div>
            </>
          ) : step < 5 ? (
            <div className="flex gap-2.5 px-3 py-2.5">
              <span className="grid size-[19px] shrink-0 place-items-center rounded-full bg-ink"><span className="spin-sm" /></span>
              <div>
                <div className="font-semibold">Applying fix · running proof
                  <span className="ml-2 inline-flex gap-1.5 align-middle">{[0, 1, 2].map((k) => <span key={k} className="run-dot" style={{ animationDelay: `${k * 260}ms` }} />)}</span>
                </div>
                <div className="mt-0.5 text-[12px] text-ink-soft">The proof test must pass 3 of 3 runs.</div>
              </div>
            </div>
          ) : (
            <div className="flex gap-2.5 px-3 py-2.5">
              <span className="grid size-[19px] shrink-0 place-items-center rounded-full bg-pass text-[11px] font-bold text-white">✓</span>
              <div>
                <div className="font-semibold text-pass">Fix verified · passes 3/3</div>
                <div className="mt-0.5 text-[12px] text-ink-soft">Existing tests still pass · no new lint errors</div>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ 1. live proof run */

const PROOF_TEST = "def test_average_of_empty_list():\n    assert average([]) == 0.0";

export function ProofCard() {
  const reduced = useReducedMotion();
  // 1 run bar · 2 fails · 3 diff · 4 passes · 5,6,7 dots · 8 verified
  const step = useTimeline([2300, 3100, 3700, 4700, 5000, 5300, 5600, 6000], reduced);
  const [typed, setTyped] = useState(0);
  useEffect(() => {
    if (reduced) {
      setTyped(PROOF_TEST.length);
      return;
    }
    let id = 0;
    const start = window.setTimeout(() => {
      id = window.setInterval(() => setTyped((n) => (n >= PROOF_TEST.length ? (clearInterval(id), n) : n + 1)), 22);
    }, 800);
    return () => (clearTimeout(start), clearInterval(id));
  }, [reduced]);

  const status =
    step >= 8 ? ["", ""] : step >= 4 ? ["running 3 times…", "text-ink-faint"] : step >= 3 ? ["applying fix…", "text-ink-faint"]
    : step >= 2 ? ["bug proven", "text-fail"] : step >= 1 ? ["running on original code…", "text-ink-faint"] : typed > 0 ? ["writing test…", "text-ink-faint"] : ["", ""];

  return (
    <div className="fade-up relative rounded-xl border border-rule bg-sheet shadow-[0_24px_60px_-30px_rgb(27_36_48/0.25)]" style={{ animationDelay: "150ms" }} aria-label="Example of how a fix is proven">
      <div className="flex items-center justify-between gap-3 border-b border-rule px-5 py-3 text-xs text-ink-soft md:text-[13px]">
        <span>How every fix is proven (illustrative example)</span>
        <span className={`code whitespace-nowrap transition-colors ${status[1]}`} aria-live="polite">{status[0]}</span>
      </div>
      <div className="code scroll-thin min-h-[5rem] overflow-x-auto overflow-y-hidden px-5 py-4 text-[12.5px] whitespace-pre sm:text-[14px] xl:text-[15px]">
        {PROOF_TEST.slice(0, typed)}
        {typed < PROOF_TEST.length && <span className="type-caret-sm" aria-hidden />}
      </div>
      <div className="relative h-0.5 bg-rule"><i className="absolute inset-y-0 left-0 bg-ink transition-[width] duration-700 ease-linear" style={{ width: step >= 1 ? "100%" : "0%" }} /></div>
      <div className={`grid transition-[grid-template-rows] duration-500 ${step >= 3 ? "grid-rows-[1fr]" : "grid-rows-[0fr]"}`}>
        <div className="code overflow-hidden px-5 text-[11.5px] leading-[1.75] sm:text-[13px] xl:text-[14px]">
          <div className="py-2">
            {[["-    return sum(xs) / len(xs)", "bg-fail-wash text-fail line-through"], ["+    if not xs: return 0.0", "bg-pass-wash text-pass"], ["+    return sum(xs) / len(xs)", "bg-pass-wash text-pass"]].map(([l, c], k) => (
              <div key={k} className={`${c} px-1 transition-all duration-300 ${step >= 3 ? "opacity-100" : "-translate-x-2 opacity-0"}`} style={{ transitionDelay: `${150 + k * 180}ms` }}>{l}</div>
            ))}
          </div>
        </div>
      </div>
      <div className="grid grid-cols-2 border-t border-rule text-sm md:text-[15px]">
        <div className={`border-r border-rule px-5 py-4 ${step === 2 ? "shake-once" : ""}`}>
          <div className="text-xs text-ink-soft">Original code</div>
          <div className={`mt-1 font-semibold text-fail transition-all duration-300 ${step >= 2 ? "opacity-100" : "translate-y-1 opacity-0"}`}>Fails: ZeroDivisionError</div>
        </div>
        <div className="px-5 py-4">
          <div className="text-xs text-ink-soft">With the agent&apos;s fix</div>
          <div className={`mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 font-semibold text-pass transition-opacity duration-300 ${step >= 4 ? "opacity-100" : "opacity-0"}`}>
            Passes, {Math.max(0, Math.min(3, step - 4))} of 3 runs
            <span className="inline-flex gap-1.5 whitespace-nowrap" aria-hidden>
              {[5, 6, 7].map((k) => <span key={k} className={`size-2.5 rounded-full border-2 transition-all duration-200 ${step >= k ? "scale-110 border-pass bg-pass" : "border-rule"}`} />)}
            </span>
          </div>
        </div>
      </div>
      <p className={`border-t border-rule px-5 py-3 text-xs text-ink-soft md:text-[13px] transition-opacity duration-500 ${step >= 8 ? "opacity-100" : "opacity-0"}`}>
        Plus: the repo&apos;s existing tests still pass, and the patch adds no lint errors.
      </p>
      <span aria-hidden className={`absolute -top-3 -right-2 rounded-md bg-pass px-2.5 py-1 text-xs font-semibold text-white shadow-sm transition-transform duration-300 ease-[cubic-bezier(.3,1.6,.5,1)] ${step >= 8 ? "scale-100 -rotate-3" : "scale-0"}`}>
        Verified
      </span>
    </div>
  );
}

/* ------------------------------------------------------------------ 3. odometer numbers */

export function Odometer({ value, className = "" }: { value: number; className?: string }) {
  const reduced = useReducedMotion();
  const [shown, setShown] = useState(0);
  const [seen, setSeen] = useState(false);
  const ref = useRef<HTMLElement>(null);
  // roll when the numbers scroll into view
  useEffect(() => {
    const el = ref.current;
    if (!el || seen) return;
    const io = new IntersectionObserver(([e]) => e.isIntersecting && setSeen(true), { threshold: 0.6 });
    io.observe(el);
    return () => io.disconnect();
  }, [seen]);
  useEffect(() => {
    if (!seen && !reduced) return;
    const id = window.setTimeout(() => setShown(value), reduced ? 0 : 60);
    return () => clearTimeout(id);
  }, [value, reduced, seen]);
  // every digit spins a full turn on its way to the value, so 0 and 10 animate as clearly as 5
  const target = String(value).split("");
  const rolled = seen || reduced ? String(shown).padStart(target.length, "0").split("") : target.map(() => "0");
  const spun = shown === value && (seen || reduced);
  return (
    <dd ref={ref} className={`flex h-8 overflow-hidden text-2xl leading-8 font-semibold tabular-nums ${className}`} aria-label={String(value)}>
      {rolled.map((d, i) => (
        <span key={rolled.length - i} aria-hidden className="block transition-transform duration-[1300ms] ease-[cubic-bezier(.2,.8,.2,1)]"
              style={{ transform: `translateY(${-(Number(d) + (spun && !reduced ? 10 : 0)) * 2}rem)`, transitionDelay: `${(rolled.length - 1 - i) * 90}ms` }}>
          {Array.from({ length: 20 }, (_, n) => <span key={n} className="block h-8">{n % 10}</span>)}
        </span>
      ))}
    </dd>
  );
}

/* ------------------------------------------------------------------ 2. live pipeline tracker */

const STAGES = [
  { label: "Clone", icon: "⤓", doing: "Cloning the repository" },
  { label: "Tests", icon: "▶", doing: "Installing and running the repo's own tests" },
  { label: "Map", icon: "⌗", doing: "Mapping the code" },
  { label: "Locate", icon: "◎", doing: "Ranking the functions most likely to be buggy" },
  { label: "Prove", icon: "✕", doing: "Writing a test that fails on the current code" },
  { label: "Fix", icon: "✎", doing: "Writing and verifying the smallest fix" },
];

function stageOf(s: ScanDetail): number {
  const order = ["queued", "cloning", "setting_up", "indexing", "ranking", "reviewing"];
  const i = order.indexOf(s.status);
  if (i < 0) return STAGES.length; // done / failed / cancelled
  if (i <= 1) return 0;
  if (i < 5) return i - 1;
  return (s.counts.proven ?? 0) + (s.counts.fixed ?? 0) > 0 ? 5 : 4;
}

export function ScanTracker({ id, onClose }: { id: string; onClose: () => void }) {
  const q = useQuery({
    queryKey: ["scan", id],
    queryFn: () => api.scan(id),
    refetchInterval: (qq) => (qq.state.data && !ACTIVE.includes(qq.state.data.status) ? false : 2000),
  });
  const s = q.data;
  const cur = s ? stageOf(s) : 0;
  const fixed = s?.counts.fixed ?? 0, proven = s?.counts.proven ?? 0;
  const ended = !!s && !ACTIVE.includes(s.status);

  let msg: React.ReactNode = s ? `${STAGES[Math.min(cur, STAGES.length - 1)].doing}…` : "Starting the scan…";
  if (ended && s) {
    msg = s.status === "done"
      ? fixed > 0 ? <a href="#scans" onClick={() => window.dispatchEvent(new CustomEvent("cv:highlight", { detail: id }))}
                       className="font-semibold text-pass underline-offset-2 hover:underline">{fixed === 1 ? "Fix verified by tests" : `${fixed} fixes verified by tests`} · see it in Recent scans ↓</a>
        : proven > 0 ? <span className="font-semibold text-fail">{proven} bug{proven > 1 ? "s" : ""} proven, no verified fix yet</span>
        : <span className="text-ink-soft">Finished: no bug could be proven with a failing test</span>
      : s.status === "failed" ? <span className="text-fail">Scan failed: {s.error ?? "see details"}</span> : <span className="text-ink-faint">Scan cancelled</span>;
  }

  return (
    <div className="tracker-in" aria-live="polite">
      <div className="relative flex justify-between">
        <div className="absolute inset-x-[14px] top-[14px] h-0.5 bg-rule">
          <i className="absolute inset-y-0 left-0 bg-pass transition-[width] duration-700"
             style={{ width: `${(ended ? (s?.status === "done" ? 1 : 0) : Math.min(cur, STAGES.length - 1) / (STAGES.length - 1)) * 100}%` }} />
        </div>
        {STAGES.map((st, k) => {
          const done = ended ? s?.status === "done" && (k < 4 || (k === 4 ? proven + fixed > 0 : fixed > 0)) : k < cur;
          const active = !ended && k === cur;
          const red = k === 4 && done && fixed === 0;
          return (
            <div key={st.label} className="relative w-[30px] text-center">
              <div className={`relative grid size-[30px] place-items-center rounded-full border-2 text-xs transition-colors duration-300 ${
                done ? red ? "border-fail bg-fail text-white" : "border-pass bg-pass text-white" : active ? "border-ink bg-sheet text-ink" : "border-rule bg-sheet text-ink-faint"}`}>
                {done && !red ? "✓" : st.icon}
                {active && <span className="pulse-ring" aria-hidden />}
              </div>
              <div className={`absolute mt-1.5 w-20 text-[11.5px] font-medium text-ink-soft ${k === 0 ? "left-0 text-left" : k === STAGES.length - 1 ? "right-0 text-right" : "left-1/2 -translate-x-1/2 text-center"}`}>{st.label}</div>
            </div>
          );
        })}
      </div>
      <div className="mt-8 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 text-[13.5px] text-ink-soft">
        <span key={String(msg)} className="fade-up">{msg}</span>
        <span className="flex gap-3 whitespace-nowrap">
          <Link href={`/scans/${id}`} className="font-medium text-ink underline-offset-2 hover:underline">{ended ? "Open report →" : "Watch live log →"}</Link>
          {ended && <button type="button" onClick={onClose} className="text-ink-faint hover:text-ink">Close</button>}
        </span>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ logo: the running "C" */

const RED_RGB = [194, 54, 43], GREEN_RGB = [31, 122, 77], INK_RGB = [27, 36, 48];
const rgb = (a: number[], b: number[], k: number) => `rgb(${a.map((v, i) => Math.round(v + (b[i] - v) * k)).join(",")})`;
const clamp01 = (x: number) => Math.min(1, Math.max(0, x));
const span = (t: number, a: number, b: number) => clamp01((t - a) / (b - a));

/**
 * The C spins like a running test (flashing red), settles open, and the check breaks out through its gap.
 * Plays on load and on hover; keeps spinning while `running` is true. `onColor` reports the red→green
 * progress so the wordmark can follow it.
 */
export function LogoMark({ running = false, replay = 0, onColor }: { running?: boolean; replay?: number; onColor?: (k: number) => void }) {
  const reduced = useReducedMotion();
  const ring = useRef<SVGCircleElement>(null);
  const group = useRef<SVGGElement>(null);
  const check = useRef<SVGPathElement>(null);
  const runRef = useRef(running);
  runRef.current = running;
  useEffect(() => {
    const r = ring.current, g = group.current, c = check.current;
    if (!r || !g || !c) return;
    const L = 2 * Math.PI * 36;
    const paint = (t: number, settleAt: number) => {
      // t in seconds since start; spin until settleAt, then settle over 0.5s and draw the check
      const close = 1 - Math.pow(1 - span(t, settleAt, settleAt + 0.5), 3);
      const red = span(t, 0.55, 0.7) * (1 - close);
      const ck = 1 - Math.pow(1 - span(t, settleAt + 0.35, settleAt + 0.8), 3);
      const spin = -90 + 430 * Math.min(t, settleAt);
      const target = Math.ceil((spin + 4) / 360) * 360 + 356; // gap ends up upper-right
      const rot = spin + (target - spin) * close;
      const arc = 0.72 + 0.08 * close;
      r.setAttribute("stroke-dasharray", `${L * arc} ${L}`);
      r.style.stroke = close > 0 ? rgb(red > 0 ? RED_RGB : INK_RGB, GREEN_RGB, close) : rgb(INK_RGB, RED_RGB, red);
      g.setAttribute("transform", `rotate(${rot} 50 50)`);
      c.style.strokeDashoffset = String(86 * (1 - ck));
      onColor?.(ck);
      return ck >= 1;
    };
    if (reduced) {
      paint(10, 0);
      return;
    }
    let raf = 0, settleAt = 1.0;
    const t0 = performance.now();
    const tick = (now: number) => {
      const t = (now - t0) / 1000;
      if (runRef.current) settleAt = Math.max(settleAt, t + 0.4); // keep spinning while a scan runs
      const done = paint(t, settleAt);
      if (!done || runRef.current) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reduced, replay, running]);
  return (
    <svg viewBox="0 0 100 100" width="22" height="22" style={{ width: "1.3em", height: "1.3em", flex: "none" }} className="overflow-visible" aria-hidden>
      <g ref={group}>
        <circle ref={ring} cx="50" cy="50" r="36" fill="none" strokeWidth="11" strokeLinecap="round" />
      </g>
      <path ref={check} d="M33 52 L46 65 L88 17" fill="none" stroke="var(--color-pass)" strokeWidth="10"
            strokeLinecap="round" strokeLinejoin="round" strokeDasharray="86" strokeDashoffset="86" />
    </svg>
  );
}

export function Logo() {
  const scans = useQuery({ queryKey: ["scans"], queryFn: () => api.scans(30), staleTime: 4000 });
  const running = !!scans.data?.some((s) => ACTIVE.includes(s.status));
  const [replay, setReplay] = useState(0);
  const word = useRef<HTMLSpanElement>(null);
  const setColor = (k: number) => word.current && (word.current.style.color = rgb(RED_RGB, GREEN_RGB, k));
  return (
    <span className="flex items-center gap-2 whitespace-nowrap" onMouseEnter={() => setReplay((n) => n + 1)}>
      <LogoMark running={running} replay={replay} onColor={setColor} />
      <span>Code<span ref={word} className="text-fail">Verify</span><span className="hidden font-medium text-ink-soft min-[360px]:inline"> Agent</span></span>
    </span>
  );
}

/* ------------------------------------------------------------------ 3D tilt + proof stack */

/** Tilts its child toward the pointer with a soft glare; on hover, two layers fan out behind it. Pointer devices only. */
export function TiltStack({ children }: { children: React.ReactNode }) {
  const reduced = useReducedMotion();
  const wrap = useRef<HTMLDivElement>(null);
  const [can, setCan] = useState(false);
  const [hover, setHover] = useState(false);
  useEffect(() => setCan(window.matchMedia("(hover: hover) and (pointer: fine)").matches), []);
  const live = can && !reduced;
  const move = (e: React.MouseEvent) => {
    const el = wrap.current;
    if (!el || !live) return;
    const r = el.getBoundingClientRect();
    const x = (e.clientX - r.left) / r.width - 0.5, y = (e.clientY - r.top) / r.height - 0.5;
    el.style.setProperty("--rx", `${(-y * 7).toFixed(2)}deg`);
    el.style.setProperty("--ry", `${(x * 9).toFixed(2)}deg`);
    el.style.setProperty("--gx", `${((x + 0.5) * 100).toFixed(1)}%`);
    el.style.setProperty("--gy", `${((y + 0.5) * 100).toFixed(1)}%`);
  };
  const leave = () => {
    setHover(false);
    wrap.current?.style.setProperty("--rx", "0deg");
    wrap.current?.style.setProperty("--ry", "0deg");
  };
  const layers = [
    { label: "Proof test written", cls: "bg-sheet text-ink-soft" },
    { label: "Fails on the original code", cls: "bg-fail-wash text-fail" },
  ];
  return (
    <div className="tilt-wrap [perspective:1200px]" onMouseMove={move} onMouseEnter={() => live && setHover(true)} onMouseLeave={leave}>
      <div ref={wrap} className={`tilt relative ${hover ? "is-fanned" : ""}`}>
        {live && layers.map((l, k) => (
          <div key={l.label} aria-hidden className={`stack-layer absolute inset-0 rounded-xl border border-rule ${l.cls}`}
               style={{ ["--i" as string]: String(layers.length - k) } as React.CSSProperties}>
            <span className="absolute top-1.5 left-4 text-[11.5px] font-medium">{l.label}</span>
          </div>
        ))}
        <div className="relative">{children}</div>
        {live && <div aria-hidden className="tilt-glare pointer-events-none absolute inset-0 rounded-xl" />}
      </div>
    </div>
  );
}
