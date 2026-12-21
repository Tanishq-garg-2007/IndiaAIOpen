import { useState } from 'react';
import { ChevronDown, ChevronRight, ShieldAlert, ShieldCheck, Wrench, Loader2 } from 'lucide-react';
import type { ToolTraceEntry } from '../types';

interface ToolTraceProps {
  entries: ToolTraceEntry[];
}

export function ToolTrace({ entries }: ToolTraceProps) {
  const [open, setOpen] = useState(false);

  if (!entries.length) return null;

  const blockedCount = entries.filter((e) => e.guardrail_status === 'BLOCKED').length;
  const runningCount = entries.filter((e) => e.guardrail_status === 'RUNNING').length;
  const totalMs = Math.round(entries.reduce((sum, e) => sum + (e.latency_ms ?? 0), 0));

  return (
    <div className="mb-2 rounded-xl border border-stone-200 bg-stone-50/80 text-xs">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-stone-600 transition hover:text-stone-900"
      >
        <span className="flex items-center gap-2 font-medium">
          {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
          <Wrench className="h-3.5 w-3.5 text-orange-500" />
          <span>
            {entries.length} MCP tool call{entries.length === 1 ? '' : 's'}
          </span>
          {runningCount > 0 && (
            <span className="inline-flex items-center gap-1 rounded-full bg-orange-100 px-2 py-0.5 text-[10px] font-semibold text-orange-700">
              <Loader2 className="h-2.5 w-2.5 animate-spin" /> Running
            </span>
          )}
          {blockedCount > 0 ? (
            <span className="inline-flex items-center gap-1 rounded-full bg-red-100 px-2 py-0.5 text-[10px] font-semibold text-red-700">
              <ShieldAlert className="h-2.5 w-2.5" /> {blockedCount} BLOCKED
            </span>
          ) : (
            runningCount === 0 && (
              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                <ShieldCheck className="h-2.5 w-2.5" /> SAFE
              </span>
            )
          )}
        </span>
        {totalMs > 0 && <span className="tabular-nums text-[11px] text-stone-400">{totalMs} ms</span>}
      </button>

      {open && (
        <div className="divide-y divide-stone-200/80 border-t border-stone-200/80">
          {entries.map((entry, idx) => {
            const isBlocked = entry.guardrail_status === 'BLOCKED';
            const isRunning = entry.guardrail_status === 'RUNNING';
            return (
              <div key={`${entry.tool}-${idx}`} className="space-y-1.5 px-3 py-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <code className="rounded bg-white px-1.5 py-0.5 font-mono text-[11px] font-semibold text-stone-800 ring-1 ring-stone-200">
                      {entry.tool}
                    </code>
                    {entry.intercepted_from && (
                      <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-800">
                        intercepted from {entry.intercepted_from}
                      </span>
                    )}
                    {isRunning ? (
                      <span className="inline-flex items-center gap-1 rounded-full bg-orange-100 px-2 py-0.5 text-[10px] font-semibold text-orange-700">
                        <Loader2 className="h-2.5 w-2.5 animate-spin" /> RUN
                      </span>
                    ) : isBlocked ? (
                      <span className="inline-flex items-center gap-1 rounded-full bg-red-100 px-2 py-0.5 text-[10px] font-semibold text-red-700">
                        <ShieldAlert className="h-2.5 w-2.5" /> BLOCKED
                        {entry.error_code ? ` · ${entry.error_code}` : ''}
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-semibold text-emerald-700">
                        <ShieldCheck className="h-2.5 w-2.5" /> SAFE
                      </span>
                    )}
                  </div>
                  {entry.latency_ms !== undefined && (
                    <span className="tabular-nums text-[11px] text-stone-500">
                      {Math.round(entry.latency_ms)} ms
                    </span>
                  )}
                </div>

                {entry.arguments && Object.keys(entry.arguments).length > 0 && (
                  <pre className="overflow-x-auto rounded-lg bg-white p-2 font-mono text-[10px] leading-relaxed text-stone-600 ring-1 ring-stone-200/70">
                    {JSON.stringify(entry.arguments, null, 2)}
                  </pre>
                )}

                {entry.preview && (
                  <p className={`text-[11px] ${isBlocked ? 'font-medium text-red-700' : 'text-stone-600'}`}>
                    {entry.preview}
                  </p>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
