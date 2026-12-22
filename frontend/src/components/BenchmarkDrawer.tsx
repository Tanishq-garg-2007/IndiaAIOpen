import { useEffect, useState } from 'react';
import { X, RefreshCw, Activity, ShieldAlert, Zap, Coins, BarChart3 } from 'lucide-react';
import { fetchBenchmarks, fetchTelemetrySummary } from '../api';
import type { BenchmarksResponse, TelemetrySummary, TurnTelemetry } from '../types';

interface BenchmarkDrawerProps {
  open: boolean;
  onClose: () => void;
  latestTelemetry: TurnTelemetry | null;
}

function formatMetric(val: unknown): string {
  if (typeof val === 'number') {
    return Number.isInteger(val) ? String(val) : val.toFixed(2);
  }
  if (typeof val === 'boolean') return val ? 'Yes' : 'No';
  if (val === null || val === undefined) return '—';
  if (typeof val === 'object') return JSON.stringify(val);
  return String(val);
}

export function BenchmarkDrawer({ open, onClose, latestTelemetry }: BenchmarkDrawerProps) {
  const [summary, setSummary] = useState<TelemetrySummary | null>(null);
  const [benchmarks, setBenchmarks] = useState<BenchmarksResponse | null>(null);
  const [loading, setLoading] = useState(false);

  async function refresh() {
    setLoading(true);
    try {
      const [s, b] = await Promise.all([fetchTelemetrySummary(), fetchBenchmarks()]);
      setSummary(s);
      setBenchmarks(b);
    } catch {
      // keep previous state
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (open) {
      refresh();
    }
  }, [open, latestTelemetry]);

  if (!open) return null;

  const benchmarkRows: Array<Record<string, unknown>> = (() => {
    if (!benchmarks?.available) return [];
    if (Array.isArray(benchmarks.providers)) return benchmarks.providers as Array<Record<string, unknown>>;
    if (Array.isArray(benchmarks.results)) return benchmarks.results as Array<Record<string, unknown>>;
    if (Array.isArray(benchmarks.models)) return benchmarks.models as Array<Record<string, unknown>>;
    if (benchmarks.summary && typeof benchmarks.summary === 'object') {
      return Object.entries(benchmarks.summary as Record<string, unknown>).map(([k, v]) =>
        typeof v === 'object' && v !== null ? { provider: k, ...(v as Record<string, unknown>) } : { provider: k, value: v },
      );
    }
    return [];
  })();

  const benchmarkColumns =
    benchmarkRows.length > 0
      ? Array.from(new Set([
          ...['clarification_accuracy', 'multi_turn_success_rate', 'answered_success_rate', 'overall_success_rate', 'direct_guardrail_blocks'],
          ...benchmarkRows.flatMap((r) => Object.keys(r)),
        ])).filter((col) => benchmarkRows.some((row) => col in row))
      : [];

  const evaluationMetrics = ['clarification_accuracy', 'multi_turn_success_rate', 'answered_success_rate', 'overall_success_rate', 'direct_guardrail_blocks'];
  const resultsObject = benchmarks?.results && !Array.isArray(benchmarks.results) && typeof benchmarks.results === 'object'
    ? benchmarks.results as Record<string, unknown>
    : benchmarks as unknown as Record<string, unknown> | null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-stone-900/30 backdrop-blur-[1px]">
      <div className="flex h-full w-full max-w-lg flex-col bg-white shadow-2xl">
        <div className="flex items-center justify-between border-b border-stone-200 px-5 py-4">
          <div className="flex items-center gap-2">
            <BarChart3 className="h-5 w-5 text-orange-500" />
            <h2 className="text-base font-bold text-stone-900">Telemetry & Benchmarks</h2>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={refresh}
              disabled={loading}
              className="rounded-lg p-1.5 text-stone-500 transition hover:bg-stone-100 hover:text-stone-900"
              title="Refresh"
            >
              <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1.5 text-stone-500 transition hover:bg-stone-100 hover:text-stone-900"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        <div className="scrollbar-thin flex-1 space-y-6 overflow-y-auto p-5">
          {/* Latest Turn */}
          <section>
            <h3 className="mb-2.5 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-stone-500">
              <Zap className="h-3.5 w-3.5 text-orange-500" /> Latest Turn
            </h3>
            {latestTelemetry ? (
              <div className="rounded-2xl border border-stone-200 bg-stone-50/70 p-4">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="rounded-full bg-white px-2.5 py-1 text-xs font-semibold text-stone-800 ring-1 ring-stone-200">
                    {latestTelemetry.provider || 'unknown'} · {latestTelemetry.model_id || 'default'}
                  </span>
                  {latestTelemetry.fallback_used && (
                    <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-bold uppercase text-amber-800">
                      Fallback used
                    </span>
                  )}
                  {latestTelemetry.guardrail_blocks_count > 0 && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-red-100 px-2 py-0.5 text-[10px] font-bold text-red-700">
                      <ShieldAlert className="h-3 w-3" /> {latestTelemetry.guardrail_blocks_count} block(s)
                    </span>
                  )}
                </div>

                <div className="mt-3 grid grid-cols-2 gap-2.5 text-xs sm:grid-cols-3">
                  <MetricCard label="Total" value={`${Math.round(latestTelemetry.total_turn_ms)} ms`} />
                  <MetricCard label="LLM TTFT" value={`${Math.round(latestTelemetry.llm_ttft_ms)} ms`} />
                  <MetricCard label="MCP Tools" value={`${Math.round(latestTelemetry.mcp_tool_ms)} ms`} />
                  <MetricCard
                    label="Tokens"
                    value={`${latestTelemetry.prompt_tokens}/${latestTelemetry.completion_tokens}`}
                  />
                  <MetricCard label="Cost (INR)" value={`₹${latestTelemetry.estimated_cost_inr.toFixed(4)}`} />
                  <MetricCard label="Cost (USD)" value={`$${latestTelemetry.estimated_cost_usd.toFixed(5)}`} />
                </div>
              </div>
            ) : (
              <p className="rounded-xl border border-dashed border-stone-200 p-4 text-xs text-stone-500">
                Send a message to inspect live provider, latency, token, and cost telemetry.
              </p>
            )}
          </section>

          {/* Aggregate Telemetry */}
          <section>
            <h3 className="mb-2.5 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-stone-500">
              <Activity className="h-3.5 w-3.5 text-emerald-500" /> Aggregate Summary
            </h3>
            {summary ? (
              <div className="space-y-3">
                <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                  <MetricCard label="Turns" value={String(summary.total_turns)} />
                  <MetricCard label="P50 Total" value={`${Math.round(summary.p50_total_ms)} ms`} />
                  <MetricCard label="P95 Total" value={`${Math.round(summary.p95_total_ms)} ms`} />
                  <MetricCard label="P50 TTFT" value={`${Math.round(summary.p50_ttft_ms)} ms`} />
                  <MetricCard label="P50 MCP" value={`${Math.round(summary.p50_mcp_ms)} ms`} />
                  <MetricCard label="Fallback %" value={`${(summary.fallback_rate * 100).toFixed(1)}%`} />
                  <MetricCard label="Avg Cost" value={`₹${summary.avg_cost_inr.toFixed(4)}`} />
                  <MetricCard label="Total Cost" value={`₹${summary.total_cost_inr.toFixed(3)}`} />
                  <MetricCard
                    label="Blocks"
                    value={String(summary.total_guardrail_blocks)}
                    accent={summary.total_guardrail_blocks > 0 ? 'red' : undefined}
                  />
                </div>

                {Object.keys(summary.providers).length > 0 && (
                  <div className="rounded-xl border border-stone-200 bg-white p-3">
                    <p className="mb-2 text-[11px] font-semibold text-stone-500">Provider Distribution</p>
                    <div className="space-y-1.5">
                      {Object.entries(summary.providers).map(([key, count]) => (
                        <div key={key} className="flex items-center justify-between text-xs">
                          <code className="truncate text-stone-700">{key}</code>
                          <span className="ml-2 rounded bg-stone-100 px-1.5 py-0.5 tabular-nums font-semibold text-stone-700">
                            {count}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <p className="text-xs text-stone-400">Loading summary…</p>
            )}
          </section>

          {/* LLM Benchmarks */}
          <section>
            <h3 className="mb-2.5 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-stone-500">
              <Coins className="h-3.5 w-3.5 text-orange-500" /> LLM Benchmark Comparison
            </h3>
            {benchmarks?.available ? (
              <>
              {benchmarks.historical === true && (
                <p className="mb-2 text-xs text-stone-500">Historical benchmark from an earlier build or scorer.</p>
              )}
              {resultsObject && evaluationMetrics.some((key) => key in resultsObject) && (
                <div className="mb-3 grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                  {evaluationMetrics.filter((key) => key in resultsObject).map((key) => (
                    <MetricCard key={key} label={key.replace(/_/g, ' ')} value={formatMetric(resultsObject[key])} />
                  ))}
                </div>
              )}
              {benchmarkRows.length > 0 ? (
                <div className="overflow-x-auto rounded-xl border border-stone-200">
                  <table className="min-w-full divide-y divide-stone-200 text-xs">
                    <thead className="bg-stone-50">
                      <tr>
                        {benchmarkColumns.map((col) => (
                          <th
                            key={col}
                            className="whitespace-nowrap px-3 py-2 text-left font-semibold text-stone-600"
                          >
                            {col.replace(/_/g, ' ')}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-stone-100 bg-white">
                      {benchmarkRows.map((row, idx) => (
                        <tr key={idx}>
                          {benchmarkColumns.map((col) => (
                            <td key={col} className="whitespace-nowrap px-3 py-2 tabular-nums text-stone-800">
                              {formatMetric(row[col])}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <pre className="max-h-72 overflow-auto rounded-xl border border-stone-200 bg-stone-50 p-3 font-mono text-[10px] text-stone-700">
                  {JSON.stringify(benchmarks, null, 2)}
                </pre>
              )}
              </>
            ) : (
              <div className="rounded-xl border border-dashed border-stone-200 p-4 text-xs text-stone-500">
                No benchmark results yet. Publish a verified run at <code>evals/current-results.json</code>.
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}

function MetricCard({ label, value, accent }: { label: string; value: string; accent?: 'red' }) {
  return (
    <div className="rounded-xl border border-stone-200 bg-white px-3 py-2">
      <div className="text-[10px] font-medium uppercase tracking-wide text-stone-400">{label}</div>
      <div
        className={`mt-0.5 tabular-nums text-sm font-bold ${
          accent === 'red' ? 'text-red-600' : 'text-stone-900'
        }`}
      >
        {value}
      </div>
    </div>
  );
}
