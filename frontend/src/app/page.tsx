"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";
import { ScanBadge, Section, ErrorNote, Loading } from "@/components/ui";
import { ACTIVE, api, timeAgo } from "@/lib/api";

function ProofStrip() {
  return (
    <div className="rounded border border-rule bg-sheet" aria-label="Example of how a fix is proven">
      <p className="border-b border-rule px-4 py-2 text-xs text-ink-soft">How every fix is proven (illustrative example)</p>
      <div className="code px-4 py-3">
        <div className="text-ink-soft">def test_average_of_empty_list():</div>
        <div className="pl-6">assert average([]) == 0.0</div>
      </div>
      <div className="grid grid-cols-2 border-t border-rule text-sm">
        <div className="border-r border-rule px-4 py-3">
          <div className="text-xs text-ink-soft">Original code</div>
          <div className="mt-1 font-semibold text-fail">Fails: ZeroDivisionError</div>
        </div>
        <div className="proof-flip px-4 py-3">
          <div className="text-xs text-ink-soft">With the agent&apos;s fix</div>
          <div className="mt-1 font-semibold text-pass">Passes, 3 of 3 runs</div>
        </div>
      </div>
      <p className="border-t border-rule px-4 py-2 text-xs text-ink-soft">
        Plus: the repo&apos;s existing tests still pass, and the patch adds no lint errors.
      </p>
    </div>
  );
}

function ScanForm() {
  const router = useRouter();
  const [url, setUrl] = useState("");
  const [max, setMax] = useState(20);
  const create = useMutation({
    mutationFn: () => api.createScan({ repo_url: url.trim(), max_functions: max }),
    onSuccess: (scan) => router.push(`/scans/${scan.id}`),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (url.trim()) create.mutate();
  };
  return (
    <form onSubmit={submit} className="mt-8 max-w-xl">
      <label htmlFor="repo" className="text-sm font-medium">Public GitHub repository (Python)</label>
      <div className="mt-1.5 flex gap-2">
        <input
          id="repo"
          type="url"
          required
          placeholder="https://github.com/owner/repo"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          className="min-w-0 flex-1 rounded border border-rule bg-sheet px-3 py-2 text-[15px] placeholder:text-ink-faint focus:border-ink focus:outline-none"
        />
        <button
          type="submit"
          disabled={create.isPending}
          className="rounded bg-ink px-4 py-2 text-[15px] font-semibold text-sheet hover:bg-ink-soft disabled:opacity-60"
        >
          {create.isPending ? "Starting…" : "Start scan"}
        </button>
      </div>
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

  return (
    <>
      <div className="grid gap-10 pt-14 md:grid-cols-[1.1fr_1fr] md:items-start">
        <div>
          <h1 className="text-[44px] leading-[1.05] font-bold tracking-tight md:text-[56px]">Bugs, proven.</h1>
          <p className="mt-4 max-w-[52ch] text-[17px] text-ink-soft">
            CodeVerify Agent scans a Python repository, picks its riskiest functions, and reports a bug only when it can
            write a test that fails on the current code. Every fix must make that test pass without breaking the
            repo&apos;s own tests.
          </p>
          <ScanForm />
        </div>
        <ProofStrip />
      </div>

      {stats.data && stats.data.scans > 0 && (
        <dl className="mt-12 grid grid-cols-2 gap-y-4 border-y border-rule py-4 text-sm sm:grid-cols-4">
          <div><dt className="text-ink-soft">Fixes verified by tests</dt><dd className="text-2xl font-semibold text-pass">{f.fixed ?? 0}</dd></div>
          <div><dt className="text-ink-soft">Bugs proven, not yet fixed</dt><dd className="text-2xl font-semibold text-fail">{f.proven ?? 0}</dd></div>
          <div><dt className="text-ink-soft">Functions reviewed</dt><dd className="text-2xl font-semibold">{stats.data.functions_reviewed}</dd></div>
          <div><dt className="text-ink-soft">Repositories scanned</dt><dd className="text-2xl font-semibold">{stats.data.repos}</dd></div>
        </dl>
      )}

      <Section title="Recent scans">
        {scans.isLoading && <Loading what="scans" />}
        {scans.isError && <ErrorNote message={`Cannot reach the API: ${scans.error.message}`} />}
        {scans.data?.length === 0 && <p className="py-6 text-sm text-ink-soft">No scans yet. Paste a repository URL above to run the first one.</p>}
        {!!scans.data?.length && (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="text-ink-soft">
                <tr>
                  <th className="py-2 pr-4 font-medium">Repository</th>
                  <th className="py-2 pr-4 font-medium">Status</th>
                  <th className="py-2 pr-4 text-right font-medium">Fixed</th>
                  <th className="py-2 pr-4 text-right font-medium">Proven</th>
                  <th className="py-2 pr-4 text-right font-medium">Suggestions</th>
                  <th className="py-2 font-medium">Started</th>
                </tr>
              </thead>
              <tbody>
                {scans.data.map((s) => (
                  <tr key={s.id} className="border-t border-rule hover:bg-sheet">
                    <td className="py-2.5 pr-4">
                      <Link href={`/scans/${s.id}`} className="font-medium underline-offset-2 hover:underline">
                        {s.repo.owner}/{s.repo.name}
                      </Link>
                    </td>
                    <td className="py-2.5 pr-4"><ScanBadge status={s.status} /></td>
                    <td className="py-2.5 pr-4 text-right font-semibold text-pass tabular-nums">{s.counts.fixed ?? 0}</td>
                    <td className="py-2.5 pr-4 text-right text-fail tabular-nums">{s.counts.proven ?? 0}</td>
                    <td className="py-2.5 pr-4 text-right text-maybe tabular-nums">{s.counts.suggestion ?? 0}</td>
                    <td className="py-2.5 text-ink-soft">{timeAgo(s.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>
    </>
  );
}
