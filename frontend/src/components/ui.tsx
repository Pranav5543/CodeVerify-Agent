"use client";

import Link from "next/link";
import type { ReactNode } from "react";
import type { FindingStatus, ScanStatus } from "@/lib/api";

const FINDING_STYLE: Record<FindingStatus, { label: string; cls: string; hint: string }> = {
  fixed: { label: "Fixed", cls: "bg-pass-wash text-pass", hint: "Bug proven by a failing test, and a fix made it pass with no regressions" },
  unverified: { label: "Fix not fully checked", cls: "bg-maybe-wash text-maybe", hint: "The fix passes the new test, but no existing test could check for regressions" },
  proven: { label: "Proven", cls: "bg-fail-wash text-fail", hint: "Bug proven by a failing test; no fix passed verification yet" },
  suggestion: { label: "Suggestion", cls: "bg-maybe-wash text-maybe", hint: "Looks like a problem but could not be proven with a test" },
  rejected: { label: "Disproven", cls: "bg-paper text-ink-faint", hint: "The agent's own test showed the code is correct" },
};

export function FindingBadge({ status }: { status: FindingStatus }) {
  const s = FINDING_STYLE[status];
  return (
    <span title={s.hint} className={`inline-flex w-fit items-center rounded px-2 py-0.5 text-xs font-semibold ${s.cls}`}>
      {s.label}
    </span>
  );
}

const SCAN_LABEL: Record<ScanStatus, string> = {
  queued: "Queued", cloning: "Cloning", setting_up: "Installing", indexing: "Indexing", ranking: "Ranking",
  reviewing: "Reviewing", done: "Done", failed: "Failed", cancelled: "Cancelled",
};

export function ScanBadge({ status }: { status: ScanStatus }) {
  const cls =
    status === "done" ? "text-pass" : status === "failed" ? "text-fail" : status === "cancelled" ? "text-ink-faint" : "text-ink";
  const active = !["done", "failed", "cancelled"].includes(status);
  return (
    <span className={`inline-flex items-center gap-1.5 text-sm font-medium ${cls}`}>
      {active && <span className="size-1.5 rounded-full bg-ink motion-safe:animate-pulse" aria-hidden />}
      {SCAN_LABEL[status]}
    </span>
  );
}

export function SeverityText({ severity }: { severity: string }) {
  const cls = severity === "critical" || severity === "high" ? "text-fail font-semibold" : "text-ink-soft";
  return <span className={`text-sm capitalize ${cls}`}>{severity}</span>;
}

export function Header() {
  return (
    <header className="border-b border-rule bg-sheet">
      <div className="mx-auto flex max-w-6xl items-center justify-between px-5 py-3">
        <Link href="/" className="text-[17px] font-bold tracking-tight">
          CodeVerify Agent
        </Link>
        <nav className="flex gap-6 text-sm text-ink-soft">
          <Link href="/" className="hover:text-ink">Scans</Link>
          <Link href="/eval" className="hover:text-ink">Accuracy</Link>
          <a href="https://github.com/Pranav5543/codeverify-agent" className="hover:text-ink">Source</a>
        </nav>
      </div>
    </header>
  );
}

export function Section({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="mt-10">
      <div className="mb-3 flex items-baseline justify-between gap-4 border-b border-rule pb-2">
        <h2 className="text-lg font-semibold">{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

export function CodeBlock({ code, label, tone = "neutral" }: { code: string; label?: string; tone?: "neutral" | "fail" | "pass" }) {
  const border = tone === "fail" ? "border-l-fail" : tone === "pass" ? "border-l-pass" : "border-l-rule";
  return (
    <figure className={`overflow-hidden rounded border border-rule border-l-4 ${border} bg-sheet`}>
      {label && <figcaption className="border-b border-rule px-3 py-1.5 text-xs text-ink-soft">{label}</figcaption>}
      <pre className="code max-h-[460px] overflow-auto p-3 whitespace-pre">{code}</pre>
    </figure>
  );
}

export function DiffView({ diff }: { diff: string }) {
  return (
    <figure className="overflow-hidden rounded border border-rule bg-sheet">
      <pre className="code max-h-[520px] overflow-auto py-2">
        {diff.split("\n").map((line, i) => {
          const cls = line.startsWith("+++") || line.startsWith("---")
            ? "text-ink-soft font-semibold"
            : line.startsWith("+")
              ? "bg-pass-wash text-pass"
              : line.startsWith("-")
                ? "bg-fail-wash text-fail"
                : line.startsWith("@@")
                  ? "text-ink-faint"
                  : "";
          return (
            <div key={i} className={`px-3 ${cls}`}>
              {line || " "}
            </div>
          );
        })}
      </pre>
    </figure>
  );
}

export function ErrorNote({ message }: { message: string }) {
  return <p role="alert" className="rounded border border-fail/40 bg-fail-wash px-3 py-2 text-sm text-fail">{message}</p>;
}

export function Loading({ what }: { what: string }) {
  return <p className="py-8 text-sm text-ink-faint">Loading {what}…</p>;
}
