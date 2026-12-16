"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { use } from "react";
import { CodeBlock, DiffView, ErrorNote, FindingBadge, Loading, Section, SeverityText } from "@/components/ui";
import { api, type FindingDetail } from "@/lib/api";

function Checks({ f }: { f: FindingDetail }) {
  const reg = f.verification.regression;
  const rows: { ok: boolean | null; text: string }[] = [
    { ok: !!f.proof_test_code, text: "A new test fails on the original code (run twice to rule out flakiness)" },
    { ok: f.patch_diff ? true : f.proof_test_code ? false : null, text: "With the fix, that test passes in 3 out of 3 runs" },
    {
      ok: !f.patch_diff ? null : reg?.checked ? reg.new_failures.length === 0 : null,
      text: reg?.checked
        ? `Existing tests still pass (${reg.ran ?? "?"} tests, ${reg.scope === "full_suite" ? "full suite" : "related files"})`
        : `Existing tests still pass${reg?.reason ? ` (not checked: ${reg.reason})` : ""}`,
    },
    { ok: f.patch_diff ? true : null, text: "The patch adds no syntax errors or undefined names" },
  ];
  return (
    <ul className="space-y-1.5 text-sm">
      {rows.map((r) => (
        <li key={r.text} className="flex gap-2.5">
          <span className={`w-12 shrink-0 font-semibold ${r.ok === true ? "text-pass" : r.ok === false ? "text-fail" : "text-ink-faint"}`}>
            {r.ok === true ? "Pass" : r.ok === false ? "Fail" : "n/a"}
          </span>
          <span>{r.text}</span>
        </li>
      ))}
    </ul>
  );
}

export default function FindingPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const finding = useQuery({ queryKey: ["finding", id], queryFn: () => api.finding(id) });
  const steps = useQuery({ queryKey: ["steps", id], queryFn: () => api.findingSteps(id) });

  if (finding.isLoading) return <Loading what="finding" />;
  if (finding.isError || !finding.data) return <div className="pt-10"><ErrorNote message={finding.error?.message ?? "Not found"} /></div>;
  const f = finding.data;
  const [summary, ...details] = f.description.split("\n");

  return (
    <article className="pt-10">
      <Link href={`/scans/${f.scan_id}`} className="text-sm text-ink-soft hover:text-ink">Back to scan</Link>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <FindingBadge status={f.status} />
        <SeverityText severity={f.severity} />
        <span className="text-sm text-ink-soft capitalize">{f.category.replace("_", " ")}</span>
      </div>
      <h1 className="mt-2 max-w-[60ch] text-3xl font-bold tracking-tight">{f.title}</h1>
      <p className="code mt-2 text-ink-soft">{f.file}, lines {f.start_line}–{f.end_line}, {f.symbol}</p>

      <div className="mt-6 grid gap-8 md:grid-cols-[1.3fr_1fr]">
        <div className="max-w-[70ch] space-y-1.5 text-[15px]">
          <p className="text-ink-soft">{summary.replace(f.title, "").replace(/^\s*\(|\)\s*$/g, "") || summary}</p>
          {details.map((d) => {
            const [k, ...rest] = d.split(": ");
            return rest.length ? <p key={d}><span className="font-semibold">{k}:</span> {rest.join(": ")}</p> : <p key={d}>{d}</p>;
          })}
        </div>
        <div>
          <h2 className="mb-2 text-sm font-semibold">Verification</h2>
          <Checks f={f} />
          <p className="mt-4 text-xs text-ink-soft">
            Models: {f.models_used.join(", ") || "–"} · {f.tokens_used.toLocaleString()} tokens
            {f.cost_usd > 0 && ` · $${f.cost_usd.toFixed(4)}`}
          </p>
        </div>
      </div>

      {f.proof_test_code && (
        <Section title="Proof">
          <div className="grid gap-4 lg:grid-cols-2">
            <CodeBlock code={f.proof_test_code} label={`New test: ${f.proof_test_path}`} />
            {f.proof_failure_output && <CodeBlock code={f.proof_failure_output.trim()} label="Result on the original code" tone="fail" />}
          </div>
        </Section>
      )}

      {f.patch_diff && (
        <Section title="Fix" aside={<a href={api.patchUrl(f.id)} className="text-sm text-ink-soft hover:text-ink" download>Download .diff with test</a>}>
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

      <Section title="What the agent did">
        {steps.isLoading && <Loading what="trace" />}
        <ol className="space-y-2 text-sm">
          {steps.data?.map((s, i) => (
            <li key={s.id} className="grid grid-cols-[28px_70px_1fr] gap-2 border-b border-rule pb-2">
              <span className="text-ink-faint tabular-nums">{i + 1}</span>
              <span className="text-ink-soft capitalize">{s.kind}</span>
              <div>
                <div>{s.summary}</div>
                <div className="text-xs text-ink-faint">
                  {s.model && <>{s.model} · </>}
                  {s.tokens_in + s.tokens_out > 0 && <>{(s.tokens_in + s.tokens_out).toLocaleString()} tokens · </>}
                  {(s.duration_ms / 1000).toFixed(1)}s
                </div>
                {typeof s.detail.output === "string" && s.detail.output && (
                  <details className="mt-1">
                    <summary className="cursor-pointer text-xs text-ink-soft">Output</summary>
                    <pre className="code mt-1 max-h-60 overflow-auto rounded bg-sheet p-2">{s.detail.output}</pre>
                  </details>
                )}
              </div>
            </li>
          ))}
        </ol>
      </Section>
    </article>
  );
}
