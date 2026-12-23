import type { Ref } from 'react';
import { ShieldAlert, Sparkles } from 'lucide-react';
import type { ChatMessage, ContextSuggestionsResponse, UserProfile } from '../types';
import { OrderTracker } from './OrderTracker';
import { ToolTrace } from './ToolTrace';
import { OrderPreviewCard } from './OrderPreviewCard';

export type SendChatMessage = (
  text: string, options?: { confirmation_id?: string; high_value_confirmed?: boolean }
) => Promise<void>;

export function ChatTranscript({
  user, context, messages, setMessages, sendMessage, reconfirmationId, activePreviewId,
  busy, limitReached, bottomRef,
}: {
  user: UserProfile;
  context: ContextSuggestionsResponse | null;
  messages: ChatMessage[];
  setMessages: React.Dispatch<React.SetStateAction<ChatMessage[]>>;
  sendMessage: SendChatMessage;
  reconfirmationId: string | null;
  activePreviewId: string | null;
  busy: boolean;
  limitReached: boolean;
  bottomRef: Ref<HTMLDivElement>;
}) {
  const quickPrompts = [
    `Find top ${user.diet} restaurants open in ${user.city}`,
    `Suggest dinner under ₹${Math.round(user.budget)}`,
    'Show my cart',
  ];
  return (
    <div className="scrollbar-thin flex-1 space-y-4 overflow-y-auto px-4 py-5 sm:px-6">
      {messages.length === 0 ? (
        <div className="mx-auto flex h-full max-w-xl flex-col items-center justify-center text-center">
          <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-gradient-to-br from-orange-500 to-amber-500 text-white shadow-md shadow-orange-500/20">
            <Sparkles className="h-6 w-6" />
          </div>
          <h2 className="mt-4 text-xl font-bold tracking-tight text-stone-900">
            Namaste {user.name.split(' ')[0]}, what are we craving?
          </h2>
          <p className="mt-1.5 text-sm text-stone-500">
            I'm Genie — every order is checked by code-level{' '}
            <span className="font-semibold text-emerald-700">{user.diet}</span> &amp; allergen
            guardrails over MCP.
          </p>

          {/* Context suggestion chips */}
          {context && context.suggestions.length > 0 && (
            <div className="mt-5 w-full">
              <p className="mb-2 text-[11px] font-semibold uppercase tracking-wide text-stone-400">
                Safe {context.meal_window} picks in {context.city}
              </p>
              <div className="flex flex-wrap justify-center gap-2">
                {context.suggestions.slice(0, 5).map((s) => (
                  <button
                    key={s.dish_id}
                    type="button"
                    onClick={() =>
                      void sendMessage(`Add ${s.name} from ${s.restaurant_name} to my cart`)
                    }
                    className="rounded-full border border-orange-200 bg-orange-50/70 px-3 py-1.5 text-xs font-medium text-orange-800 transition hover:bg-orange-100"
                  >
                    {s.name} · ₹{s.price.toFixed(0)}
                  </button>
                ))}
              </div>
            </div>
          )}

          <div className="mt-5 flex flex-wrap justify-center gap-2">
            {quickPrompts.map((p) => (
              <button
                key={p}
                type="button"
                onClick={() => void sendMessage(p)}
                className="rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs font-medium text-stone-700 transition hover:border-stone-300 hover:bg-stone-100"
              >
                {p}
              </button>
            ))}
          </div>
        </div>
      ) : (
        messages.map((msg) => {
          const isUser = msg.role === 'user';
          return (
            <div key={msg.id} className={`flex ${isUser ? 'justify-end' : 'justify-start'}`}>
              <div className={isUser ? 'max-w-[82%]' : 'w-full max-w-[92%]'}>
                {isUser ? (
                  <div className="rounded-2xl rounded-tr-sm bg-stone-900 px-4 py-2.5 text-sm text-white shadow-sm">
                    {msg.content}
                  </div>
                ) : (
                  <div className="space-y-2">
                    {msg.toolTrace.length > 0 && <ToolTrace entries={msg.toolTrace} />}

                    {(msg.content || msg.streaming) && (
                      <div className="rounded-2xl rounded-tl-sm border border-stone-200/80 bg-[#FAFAF8] px-4 py-3 text-sm leading-relaxed text-stone-800 whitespace-pre-wrap">
                        {msg.content}
                        {msg.streaming && (
                          <span className="ml-1 inline-block h-3.5 w-1.5 animate-pulse bg-orange-500 align-middle" />
                        )}
                      </div>
                    )}

                    {msg.error && (
                      <div className="flex items-start gap-2 rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs font-medium text-red-700">
                        <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
                        <span>{msg.error}</span>
                      </div>
                    )}

                    {/* Inline Order Preview & Confirm Card */}
                    {msg.preview && msg.preview.ok && msg.preview.cart && msg.preview.confirmation_id && !msg.order && (
                      <OrderPreviewCard
                        preview={msg.preview}
                        readyToReconfirm={reconfirmationId === msg.preview.confirmation_id}
                        disabled={busy || limitReached || activePreviewId !== msg.preview.confirmation_id}
                        onConfirm={() => {
                          const cid = msg.preview!.confirmation_id!;
                          const hvConfirmed = reconfirmationId === cid;
                          const startsHighValue = msg.preview!.high_value_reconfirm_required && !hvConfirmed;
                          void sendMessage(startsHighValue ? 'Confirm my order' : 'Confirm and place my order', {
                            confirmation_id: cid,
                            high_value_confirmed: hvConfirmed,
                          });
                        }}
                      />
                    )}

                    {/* Inline Live Order Tracker */}
                    {msg.order && (
                      <OrderTracker
                        order={msg.order}
                        onOrderUpdated={(updated) => {
                          setMessages((prev) =>
                            prev.map((m) => (m.id === msg.id ? { ...m, order: updated } : m)),
                          );
                        }}
                      />
                    )}

                    {/* Voice latency chips */}
                    {msg.voiceLatencies && (
                      <div className="flex flex-wrap gap-1.5 text-[10px]">
                        <LatencyChip label="STT" ms={msg.voiceLatencies.stt_ms} />
                        <LatencyChip label="LLM TTFT" ms={msg.voiceLatencies.llm_ttft_ms} />
                        <LatencyChip label="MCP" ms={msg.voiceLatencies.mcp_tool_ms} />
                        <LatencyChip label="TTS" ms={msg.voiceLatencies.tts_ms} />
                        <LatencyChip label="Total" ms={msg.voiceLatencies.total_turn_ms} strong />
                        {msg.voiceLatencies.tts_error && (
                          <span className="rounded-full bg-amber-100 px-2 py-0.5 text-amber-800">
                            TTS skipped
                          </span>
                        )}
                      </div>
                    )}

                    {/* Subtle telemetry pill */}
                    {msg.telemetry && !msg.streaming && (
                      <div className="flex flex-wrap items-center gap-2 px-1 text-[10px] text-stone-400">
                        <span>
                          {msg.telemetry.provider || 'llm'} · {msg.telemetry.model_id || 'default'}
                        </span>
                        {msg.telemetry.fallback_used && (
                          <span className="rounded bg-amber-100 px-1.5 py-0.5 font-semibold text-amber-800">
                            fallback
                          </span>
                        )}
                        <span className="tabular-nums">
                          {Math.round(msg.telemetry.total_turn_ms)} ms
                        </span>
                        <span className="tabular-nums">
                          ₹{msg.telemetry.estimated_cost_inr.toFixed(4)}
                        </span>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          );
        })
      )}
      <div ref={bottomRef} />
    </div>
  );
}

function LatencyChip({ label, ms, strong }: { label: string; ms: number; strong?: boolean }) {
  return (
    <span
      className={`rounded-full px-2 py-0.5 tabular-nums ${
        strong
          ? 'bg-stone-900 font-semibold text-white'
          : 'bg-stone-100 font-medium text-stone-600'
      }`}
    >
      {label}: {Math.round(ms)}ms
    </span>
  );
}
