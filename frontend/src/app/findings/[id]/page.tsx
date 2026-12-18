"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { use } from "react";
import { CodeBlock, DiffView, ErrorNote, FindingBadge, Loading, Section } from "@/components/ui";
import { api, type FindingDetail } from "@/lib/api";

function Checks({ f }: { f: FindingDetail }) {
  const reg = f.verification.regression;
  const rows: { ok: boolean | null; title: string; text: string }[] = [
    { ok: !!f.proof_test_code, title: "Bug reproduced", text: "A new test fails on the original code (run twice, so it isn't a fluke)." },
    { ok: f.patch_diff ? true : f.proof_test_code ? false : null, title: "Fix works", text: "With the fix, the same test passes 3 out of 3 runs." },
    {
      ok: !f.patch_diff ? null : reg?.checked ? reg.new_failures.length === 0 : null,
      title: "Nothing else broke",
      text: reg?.checked
        ? `The repo's existing tests still pass (${reg.ran ?? "?"} test${reg.ran === 1 ? "" : "s"}, ${reg.scope === "full_suite" ? "full suite" : "related files"}).`
        : `Existing tests were not checked${reg?.reason ? `: ${reg.reason}` : "."}`,
    },
    { ok: f.patch_diff ? true : null, title: "Clean patch", text: "No syntax errors or undefined names added." },
  ];
  return (
    <ol className="relative space-y-3.5">
      {rows.map((r, i) => (
        <li key={r.title} className="relative flex gap-3">
          {i < rows.length - 1 && <span aria-hidden className={`absolute top-7 left-[11px] h-[calc(100%-4px)] w-0.5 ${r.ok ? "bg-pass/40" : "bg-rule"}`} />}
          <span className={`relative z-10 grid size-6 shrink-0 place-items-center rounded-full text-xs font-bold ${
            r.ok === true ? "bg-pass text-white" : r.ok === false ? "bg-fail text-white" : "border border-rule bg-sheet text-ink-faint"}`}>
            {r.ok === true ? "✓" : r.ok === false ? "✕" : "–"}
          </span>
          <div className="pt-0.5">
            <div className="text-[13px] font-semibold">{r.title}</div>
            <div className="text-[12.5px] text-ink-soft">{r.text}</div>
          </div>
        </li>
      ))}
    </ol>
  );
}

/** Splits the agent's description ("Trigger: …", "Expected: …", …) into fields; values can span lines. */
function parseDescription(desc: string) {
  const lines = desc.split("\n");
  const out: Record<string, string> = {};
  let key = "", evidenceType = "";
  for (const line of lines.slice(1)) {
    const m = line.match(/^(Trigger|Expected|Actual|Explanation|Evidence)(?: \(([^)]*)\))?: ?(.*)$/);
    if (m) {
      key = m[1];
      if (m[1] === "Evidence") evidenceType = m[2] ?? "";
      out[key] = m[3];
    } else if (key) {
      out[key] += "\n" + line;
    }
  }
  return { ...out, evidenceType };
}

const STEP_LABEL: Record<string, string> = {
  read_issue: "Read the issue",
  pick: "Picked the function",
  analyze: "Analysed the code",
  review: "Reviewed the code",
  prove: "Wrote a proof test",
  verify: "Ran the test",
  judge: "Independent review",
  fix: "Wrote the fix",
};

const EVIDENCE_LABEL: Record<string, string> = {
  issue_report: "From the GitHub issue",
  docstring: "From the function's docstring",
  spec: "From the documented behaviour",
  test: "From the repo's own tests",
  none: "",
};

export default function FindingPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const finding = useQuery({ queryKey: ["finding", id], queryFn: () => api.finding(id) });
  const steps = useQuery({ queryKey: ["steps", id], queryFn: () => api.findingSteps(id) });

  if (finding.isLoading) return <Loading what="finding" />;
  if (finding.isError || !finding.data) return <div className="pt-10"><ErrorNote message={finding.error?.message ?? "Not found"} /></div>;
  const f = finding.data;
  const d = parseDescription(f.description) as Record<string, string>;
  const evidence = (d.Evidence ?? "").replace(/\*\*/g, "").trim();
  const issueUrl = evidence.match(/https:\/\/github\.com\/\S+?\/issues\/\d+/)?.[0];
  const sevPill: Record<string, string> = { critical: "bg-fail text-white", high: "bg-fail-wash text-fail", medium: "bg-maybe-wash text-maybe", low: "bg-paper text-ink-soft" };

  return (
    <article className="mx-auto max-w-[1240px] pt-8 pb-6">
      <Link href={`/scans/${f.scan_id}`} className="group inline-flex items-center gap-1.5 text-sm text-ink-soft hover:text-ink">
        <span className="transition-transform group-hover:-translate-x-0.5">&larr;</span> Back to scan
      </Link>
      <div className="mt-4 flex flex-wrap items-center gap-2">
        <FindingBadge status={f.status} />
        <span className={`rounded-full px-2.5 py-0.5 text-xs font-semibold capitalize ${sevPill[f.severity] ?? sevPill.low}`}>{f.severity}</span>
        <span className="rounded-full border border-rule px-2.5 py-0.5 text-xs text-ink-soft capitalize">{f.category.replace("_", " ")}</span>
      </div>
      <h1 className="mt-3 max-w-[48ch] text-2xl leading-tight font-bold tracking-tight md:text-[28px]">{f.title}</h1>
      <p className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-ink-soft">
        <span className="code">{f.file}</span>
        <span className="text-ink-faint">lines {f.start_line}–{f.end_line}</span>
        <span className="code rounded bg-sheet px-1.5 py-0.5 text-[12px] text-ink">{f.symbol.split("::").pop()}()</span>
      </p>

      <div className="mt-8 grid gap-8 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)] lg:gap-12">
        <div className="min-w-0 space-y-6">
          {(d.Trigger || d.Expected || d.Actual) && (
            <section>
              <h2 className="mb-3 text-sm font-semibold">What goes wrong</h2>
              <div className="overflow-hidden rounded-xl border border-rule bg-sheet">
                {d.Trigger && (
                  <div className="border-b border-rule px-4 py-3">
                    <div className="mb-1 text-xs text-ink-faint">Run this</div>
                    <pre className="code scroll-thin max-h-48 overflow-auto text-[12.5px] whitespace-pre-wrap break-words text-ink">{d.Trigger.trim()}</pre>
                  </div>
                )}
                <div className="grid sm:grid-cols-2">
                  <div className="border-b border-rule px-4 py-3 sm:border-r sm:border-b-0">
                    <div className="mb-1 text-xs text-ink-faint">Expected</div>
                    <div className={`scroll-thin max-h-44 overflow-auto pr-1 break-words text-pass ${(d.Expected?.length ?? 0) > 80 ? "text-[13px] leading-relaxed" : "code text-[12.5px] font-semibold"}`}>{d.Expected?.trim() || "–"}</div>
                  </div>
                  <div className="px-4 py-3">
                    <div className="mb-1 text-xs text-ink-faint">Actually returns</div>
                    <div className={`scroll-thin max-h-44 overflow-auto pr-1 break-words text-fail ${(d.Actual?.length ?? 0) > 80 ? "text-[13px] leading-relaxed" : "code text-[12.5px] font-semibold"}`}>{d.Actual?.trim() || "–"}</div>
                  </div>
                </div>
              </div>
            </section>
          )}
          {d.Explanation && (
            <section>
              <h2 className="mb-2 text-sm font-semibold">Why it happens</h2>
              <p className="max-w-[75ch] text-[14px] leading-relaxed text-ink-soft">{d.Explanation.trim()}</p>
            </section>
          )}
          {evidence && evidence !== "none given" && (
            <details className="group rounded-xl border border-rule bg-sheet px-4 py-3">
              <summary className="flex cursor-pointer list-none items-center justify-between gap-3 text-sm">
                <span><span className="font-semibold">Evidence</span>
                  <span className="text-ink-soft"> · {EVIDENCE_LABEL[d.evidenceType] ?? d.evidenceType}</span></span>
                <span className="flex items-center gap-3">
                  {issueUrl && <a href={issueUrl} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()} className="text-ink-soft hover:text-ink">Open issue ↗</a>}
                  <span className="text-ink-faint transition-transform group-open:rotate-180">⌄</span>
                </span>
              </summary>
              <pre className="code scroll-thin mt-3 max-h-72 overflow-auto text-[12.5px] whitespace-pre-wrap text-ink-soft">{evidence.replace(issueUrl ?? "\u0000", "").replace(/^GitHub issue\s*:?\s*/i, "").replace(/```\w*/g, "").trim()}</pre>
            </details>
          )}
        </div>
        <aside className="h-fit rounded-xl border border-rule bg-sheet p-5">
          <h2 className="mb-4 text-sm font-semibold">How this was verified</h2>
          <Checks f={f} />
          <p className="mt-5 border-t border-rule pt-3 text-xs text-ink-faint">
            Model: {f.models_used.join(", ") || "–"} · {f.tokens_used.toLocaleString()} tokens
            {f.cost_usd > 0 && ` · $${f.cost_usd.toFixed(4)}`}
          </p>
        </aside>
      </div>

      {f.proof_test_code && (
        <Section title="The proof test">
          <div className="grid items-start gap-4 lg:grid-cols-2">
            <CodeBlock wrap code={f.proof_test_code} label={`New test: ${f.proof_test_path}`} />
            {f.proof_failure_output && <CodeBlock wrap code={f.proof_failure_output.trim()} label="Result on the original code" tone="fail" />}
          </div>
        </Section>
      )}

      {f.patch_diff && (
        <Section title="The fix" aside={<a href={api.patchUrl(f.id)} className="text-sm text-ink-soft hover:text-ink" download>Download .diff with test</a>}>
          <DiffView diff={f.patch_diff} />
        </Section>
      )}

      {(f.status === "suggestion" || f.status === "rejected") && (
        <p className={`mt-8 max-w-[70ch] text-sm ${f.status === "rejected" ? "text-ink-soft" : "text-maybe"}`}>
          {f.status === "rejected" ? "Disproven: " : "This is a suggestion, not a proven bug: "}
          {(() => {
            const v = f.verification as { reason?: string; detail?: string };
            switch (v.reason) {
              case "not_testable":
                return "the issue can't be shown with a deterministic test (for example it depends on an external program or service).";
              case "static_only_mode":
                return "the repository's dependencies could not be installed, so no tests could run.";
              case "weak_proof":
                return `a test failed, but it doesn't really prove a bug: ${v.detail ?? ""}`;
              case "judge_intended_behavior":
                return `an independent review found this is the function's intended behaviour. ${v.detail ?? ""}`;
              case "judge_invented_requirement":
                return `an independent review found the test demands behaviour the code never promised. ${v.detail ?? ""}`;
              case "judge_test_problem":
                return `an independent review found the test fails for reasons unrelated to the code. ${v.detail ?? ""}`;
              default:
                return f.status === "rejected"
                  ? "the agent's own test showed the code behaves correctly."
                  : "the agent could not write a test that demonstrates it.";
            }
          })()}
        </p>
      )}

      <Section title="What the agent did" aside={steps.data?.length ? <span className="text-sm text-ink-faint">{steps.data.length} steps</span> : undefined}>
        {steps.isLoading && <Loading what="trace" />}
        <ol className="relative">
          {steps.data?.map((s, i) => {
            const label = STEP_LABEL[s.kind] ?? s.kind.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
            const summary = s.model ? s.summary.replace(` via ${s.model}`, "").replace(/^[a-z_]+$/, "") : s.summary;
            const tone = /fail|error|reject|weak|missed/i.test(s.summary) && !/proven/i.test(s.summary) ? "bg-fail" : s.kind === "verify" ? "bg-pass" : "bg-ink";
            const last = i === (steps.data?.length ?? 0) - 1;
            return (
              <li key={s.id} className="relative grid min-w-0 grid-cols-[28px_minmax(0,1fr)] gap-x-3 pb-4">
                {!last && <span aria-hidden className="absolute top-6 bottom-0 left-[13px] w-0.5 bg-rule" />}
                <span className={`relative z-10 mt-0.5 grid size-7 place-items-center rounded-full text-[11px] font-semibold text-white ${tone}`}>{i + 1}</span>
                <div className="min-w-0 rounded-lg border border-rule bg-sheet px-4 py-2.5">
                  <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5">
                    <span className="text-[13.5px] font-semibold">{label}{summary && <span className="font-normal text-ink-soft"> · {summary}</span>}</span>
                    <span className="text-[12px] whitespace-nowrap text-ink-faint">
                      {s.model && <>{s.model.split("/").pop()} · </>}
                      {s.tokens_in + s.tokens_out > 0 && <>{(s.tokens_in + s.tokens_out).toLocaleString()} tokens · </>}
                      {(s.duration_ms / 1000).toFixed(1)}s
                    </span>
                  </div>
                  {typeof s.detail.output === "string" && s.detail.output && (
                    <details className="group mt-2">
                      <summary className="inline-flex cursor-pointer list-none items-center gap-1 text-[12.5px] text-ink-soft hover:text-ink">
                        <span className="transition-transform group-open:rotate-90">▸</span> Show output
                      </summary>
                      <pre className="code scroll-thin mt-2 max-h-72 overflow-auto rounded-md border border-rule bg-white p-3 break-words whitespace-pre-wrap" style={{ fontSize: "11px", lineHeight: 1.6 }}>{s.detail.output}</pre>
                    </details>
                  )}
                </div>
              </li>
            );
          })}
        </ol>
      </Section>
    </article>
  );
}
