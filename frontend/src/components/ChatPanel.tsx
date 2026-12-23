import { useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react';
import {
  Send,
  Sparkles,
  ShieldAlert,
  ShieldCheck,
  Clock,
  CloudRain,
  Sun,
  Loader2,
  CheckCircle2,
  AlertTriangle,
} from 'lucide-react';
import { fetchCart, fetchContextSuggestions, streamChat } from '../api';
import type {
  CartState,
  ChatMessage,
  ContextSuggestionsResponse,
  OrderRecord,
  PreviewOrderOutput,
  ToolTraceEntry,
  TurnTelemetry,
  UserProfile,
  VoiceLatencies,
  VoiceTurnResponse,
} from '../types';
import { ToolTrace } from './ToolTrace';
import { OrderTracker } from './OrderTracker';
import { VoiceConsole } from './VoiceConsole';

export interface ChatPanelHandle {
  previewCart: () => Promise<void>;
}

interface ChatPanelProps {
  ref?: Ref<ChatPanelHandle>;
  user: UserProfile;
  messages: ChatMessage[];
  setMessages: React.Dispatch<React.SetStateAction<ChatMessage[]>>;
  conversationId: string | null;
  setConversationId: (id: string | null) => void;
  onCartChange: (cart: CartState) => void;
  onTelemetry: (t: TurnTelemetry) => void;
}

export function ChatPanel({
  ref,
  user,
  messages,
  setMessages,
  conversationId,
  setConversationId,
  onCartChange,
  onTelemetry,
}: ChatPanelProps) {
  const [input, setInput] = useState('');
  const [busy, setBusy] = useState(false);
  const [context, setContext] = useState<ContextSuggestionsResponse | null>(null);
  const [reconfirmationId, setReconfirmationId] = useState<string | null>(null);
  const [activePreviewId, setActivePreviewId] = useState<string | null>(null);
  const [turnNumber, setTurnNumber] = useState(0);
  const [turnLimit, setTurnLimit] = useState(0);
  const limitReached = turnLimit > 0 && turnNumber >= turnLimit;
  const bottomRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    let active = true;
    fetchContextSuggestions(5)
      .then((res) => {
        if (active) setContext(res);
      })
      .catch(() => {
        if (active) setContext(null);
      });
    return () => {
      active = false;
    };
  }, [user.id, user.city, user.diet, user.allergens.join(',')]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages.length, busy]);

  async function refreshCartSafe() {
    try {
      const res = await fetchCart();
      onCartChange(res.cart);
    } catch {
      // ignore
    }
  }

  async function sendMessage(
    rawText: string,
    options: { confirmation_id?: string; high_value_confirmed?: boolean } = {},
  ) {
    const text = rawText.trim();
    if (!text || busy || limitReached) return;
    setActivePreviewId(null);
    setReconfirmationId(null);

    const history = messages
      .filter((m) => !m.error && m.content.trim())
      .slice(-10)
      .map((m) => ({ role: m.role, content: m.content }));

    const userMsgId = crypto.randomUUID();
    const assistantMsgId = crypto.randomUUID();

    setMessages((prev) => [
      ...prev,
      { id: userMsgId, role: 'user', content: text, toolTrace: [] },
      { id: assistantMsgId, role: 'assistant', content: '', toolTrace: [], streaming: true },
    ]);
    setInput('');
    setBusy(true);

    try {
      await streamChat(
        {
          message: text,
          conversation_id: conversationId,
          history,
          confirmation_id: options.confirmation_id,
          high_value_confirmed: options.high_value_confirmed ?? false,
        },
        (event, rawData) => {
          const data = (rawData ?? {}) as Record<string, unknown>;
          if (event === 'token') {
            const chunk = typeof data.text === 'string' ? data.text : '';
            if (!chunk) return;
            setMessages((prev) =>
              prev.map((m) => (m.id === assistantMsgId ? { ...m, content: m.content + chunk } : m)),
            );
          } else if (event === 'tool_start') {
            const entry: ToolTraceEntry = {
              tool: String(data.tool ?? 'tool'),
              arguments: (data.arguments as Record<string, unknown>) ?? {},
              guardrail_status: 'RUNNING',
            };
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId ? { ...m, toolTrace: [...m.toolTrace, entry] } : m,
              ),
            );
          } else if (event === 'tool_result') {
            const result = data as unknown as ToolTraceEntry;
            setMessages((prev) =>
              prev.map((m) => {
                if (m.id !== assistantMsgId) return m;
                const copy = [...m.toolTrace];
                let idx = -1;
                for (let i = copy.length - 1; i >= 0; i--) {
                  if (copy[i].tool === result.tool && copy[i].guardrail_status === 'RUNNING') {
                    idx = i;
                    break;
                  }
                }
                if (idx >= 0) copy[idx] = result;
                else copy.push(result);
                return { ...m, toolTrace: copy };
              }),
            );
            if (['add_to_cart', 'place_order', 'preview_order'].includes(result.tool)) {
              void refreshCartSafe();
            }
          } else if (event === 'preview') {
            const preview = data as unknown as PreviewOrderOutput;
            setReconfirmationId(null);
            setActivePreviewId(preview.confirmation_id ?? null);
            setMessages((prev) =>
              prev.map((m) => (m.id === assistantMsgId ? { ...m, preview } : m)),
            );
            if (preview.cart) onCartChange(preview.cart);
          } else if (event === 'reconfirmation') {
            const id = typeof data.confirmation_id === 'string' ? data.confirmation_id : null;
            setReconfirmationId(id);
            setActivePreviewId(id);
          } else if (event === 'order') {
            const order = data as unknown as OrderRecord;
            setReconfirmationId(null);
            setMessages((prev) =>
              prev.map((m) => (m.id === assistantMsgId ? { ...m, order } : m)),
            );
            void refreshCartSafe();
          } else if (event === 'telemetry') {
            const t = data as unknown as TurnTelemetry;
            onTelemetry(t);
            setMessages((prev) =>
              prev.map((m) => (m.id === assistantMsgId ? { ...m, telemetry: t } : m)),
            );
          } else if (event === 'done') {
            if (typeof data.conversation_id === 'string') {
              setConversationId(data.conversation_id);
            }
            const currentTurn = data.turn_number;
            if (typeof currentTurn === 'number') setTurnNumber((previous) => Math.max(previous, currentTurn));
            if (typeof data.turn_limit === 'number') setTurnLimit(data.turn_limit);
            const reply = typeof data.reply === 'string' ? data.reply : '';
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? {
                      ...m,
                      content: reply || m.content,
                      streaming: false,
                      preview: 'preview' in data ? (data.preview as PreviewOrderOutput | null) : m.preview,
                      order: (data.order as OrderRecord | null) ?? m.order,
                      telemetry: (data.telemetry as TurnTelemetry | null) ?? m.telemetry,
                    }
                  : m,
              ),
            );
          } else if (event === 'error') {
            const errMsg = typeof data.message === 'string' ? data.message : 'Agent error';
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId ? { ...m, error: errMsg, streaming: false } : m,
              ),
            );
          }
        },
      );
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Stream failed';
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantMsgId ? { ...m, error: msg, streaming: false } : m,
        ),
      );
    } finally {
      setMessages((prev) =>
        prev.map((m) => (m.id === assistantMsgId ? { ...m, streaming: false } : m)),
      );
      setBusy(false);
    }
  }

  useImperativeHandle(ref, () => ({
    previewCart: () => sendMessage('Preview my cart'),
  }));

  function handleVoiceResult(res: VoiceTurnResponse) {
    setReconfirmationId(res.reconfirmation_id ?? null);
    setActivePreviewId(res.reconfirmation_id ?? res.preview?.confirmation_id ?? null);
    if (res.conversation_id) setConversationId(res.conversation_id);
    const currentTurn = res.turn_number;
    if (typeof currentTurn === 'number') setTurnNumber((previous) => Math.max(previous, currentTurn));
    if (typeof res.turn_limit === 'number') setTurnLimit(res.turn_limit);
    if (res.telemetry) onTelemetry(res.telemetry);
    const latencies: VoiceLatencies = {
      stt_ms: res.stt_ms,
      llm_ttft_ms: res.llm_ttft_ms,
      mcp_tool_ms: res.mcp_tool_ms,
      tts_ms: res.tts_ms,
      total_turn_ms: res.total_turn_ms,
      keyterms_count: res.keyterms_count,
      tts_error: res.tts_error,
    };
    setMessages((prev) => [
      ...prev,
      {
        id: crypto.randomUUID(),
        role: 'user',
        content: res.transcript || '(voice input)',
        toolTrace: [],
      },
      {
        id: crypto.randomUUID(),
        role: 'assistant',
        content: res.reply,
        toolTrace: res.tool_trace ?? [],
        preview: res.preview,
        order: res.order,
        telemetry: res.telemetry,
        voiceLatencies: latencies,
      },
    ]);
    void refreshCartSafe();
  }

  function handleVoiceError(message: string) {
    setMessages((prev) => [
      ...prev,
      {
        id: crypto.randomUUID(),
        role: 'assistant',
        content: '',
        toolTrace: [],
        error: message,
      },
    ]);
  }

  const quickPrompts = [
    `Find top ${user.diet} restaurants open in ${user.city}`,
    `Suggest dinner under ₹${Math.round(user.budget)}`,
    'Show my cart',
  ];

  const weatherIcon =
    context?.weather.condition === 'rainy' ? (
      <CloudRain className="h-3.5 w-3.5 text-sky-500" />
    ) : (
      <Sun className="h-3.5 w-3.5 text-amber-500" />
    );

  function startNewChat() {
    setMessages([]);
    setConversationId(crypto.randomUUID());
    setReconfirmationId(null);
    setActivePreviewId(null);
    setTurnNumber(0);
    setInput('');
  }

  return (
    <section className="flex h-full flex-col overflow-hidden rounded-2xl border border-stone-200 bg-white shadow-sm">
      {/* Contextual IST / weather header strip */}
      {context && (
        <div className="flex flex-wrap items-center gap-2 border-b border-stone-100 bg-orange-50/40 px-4 py-2 text-[11px] text-stone-600">
          <span className="inline-flex items-center gap-1 font-semibold text-stone-800">
            {weatherIcon}
            {context.weather.temperature_c !== null
              ? `${context.weather.temperature_c}°C ${context.weather.condition}`
              : context.meal_window}
          </span>
          <span className="text-stone-300">·</span>
          <span className="inline-flex items-center gap-1">
            <Clock className="h-3 w-3 text-orange-500" /> {context.ist_time} ({context.meal_window})
          </span>
          <span>{context.weather.source === "open-meteo" ? "Live weather" : "Time-based suggestions"}</span>
          {context.reason && <span className="hidden text-stone-500 sm:inline">— {context.reason}</span>}
        </div>
      )}

      {/* Messages area */}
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

      {/* Composer */}
      <div className="border-t border-stone-200 bg-white p-3">
        {limitReached && (
          <div className="flex items-center justify-between gap-3 text-sm text-stone-700">
            <span>You've used all {turnLimit} turns. Your cart is saved.</span>
            <button
              type="button"
              onClick={startNewChat}
              disabled={busy}
              className="rounded-xl bg-orange-500 px-3 py-2 font-semibold text-white"
            >
              Start new chat
            </button>
          </div>
        )}
        {!limitReached && (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void sendMessage(input);
          }}
          className="flex items-center gap-2"
        >
          <input
            type="text"
            value={input}
            onChange={(e) => setInput(e.target.value)}
            disabled={busy}
            placeholder="Ask Genie: 'Order Jain paneer under ₹400, no peanuts'…"
            className="h-10 flex-1 rounded-xl border border-stone-200 bg-stone-50 px-3.5 text-sm text-stone-900 placeholder-stone-400 outline-none transition focus:border-orange-400 focus:bg-white"
          />
          <VoiceConsole
            disabled={busy}
            conversationId={conversationId}
            history={messages
              .filter((m) => !m.error && m.content.trim())
              .slice(-10)
              .map((m) => ({ role: m.role, content: m.content }))}
            onVoiceResult={handleVoiceResult}
            onVoiceError={handleVoiceError}
          />
          <button
            type="submit"
            disabled={busy || !input.trim()}
            className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-orange-500 text-white shadow-sm transition hover:bg-orange-600 disabled:cursor-not-allowed disabled:opacity-40"
            title="Send"
          >
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
          </button>
        </form>
        )}
      </div>
    </section>
  );
}

function OrderPreviewCard({
  preview,
  readyToReconfirm,
  disabled,
  onConfirm,
}: {
  preview: PreviewOrderOutput;
  readyToReconfirm: boolean;
  disabled: boolean;
  onConfirm: () => void;
}) {
  const cart = preview.cart!;
  const needsHv = preview.high_value_reconfirm_required;

  return (
    <div className="rounded-2xl border border-orange-200 bg-orange-50/40 p-4 shadow-sm">
      <div className="flex items-start justify-between gap-2">
        <div>
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-bold text-emerald-700">
            <ShieldCheck className="h-3 w-3" /> PRE-VERIFIED ORDER PREVIEW
          </span>
          <h4 className="mt-1.5 text-sm font-bold text-stone-900">
            {cart.restaurant_name || 'Your Order'}
          </h4>
        </div>
        <div className="text-right">
          <div className="tabular-nums text-base font-extrabold text-stone-900">
            ₹{cart.total.toFixed(2)}
          </div>
          <div className="text-[11px] text-stone-500">ETA ~{cart.eta_min} min</div>
        </div>
      </div>

      <ul className="mt-3 divide-y divide-orange-200/50 rounded-xl bg-white px-3 py-1 text-xs ring-1 ring-orange-100">
        {cart.items.map((item) => (
          <li key={item.dish_id} className="flex justify-between py-1.5">
            <span className="text-stone-700">
              {item.quantity}× {item.dish_name}
            </span>
            <span className="tabular-nums font-medium text-stone-900">
              ₹{item.line_total.toFixed(0)}
            </span>
          </li>
        ))}
      </ul>

      {preview.delivery_address && (
        <p className="mt-2 text-xs text-stone-600">Deliver to {preview.delivery_address}</p>
      )}

      {preview.warnings && preview.warnings.length > 0 && (
        <div className="mt-2.5 space-y-1">
          {preview.warnings.map((w, i) => (
            <div
              key={i}
              className="flex items-start gap-1.5 rounded-lg bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800 ring-1 ring-amber-200/70"
            >
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>{w}</span>
            </div>
          ))}
        </div>
      )}

      <div className="mt-3 flex items-center justify-between gap-2">
        <span className="font-mono text-[10px] text-stone-400">
          id: {preview.confirmation_id?.slice(0, 10)}
        </span>
        <button
          type="button"
          onClick={onConfirm}
          disabled={disabled}
          className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-4 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-emerald-700 disabled:cursor-not-allowed disabled:opacity-40"
        >
          <CheckCircle2 className="h-3.5 w-3.5" />
          {needsHv ? (readyToReconfirm ? 'Confirm Again & Place Order' : 'Confirm Order') : 'Confirm & Place Order'}
        </button>
      </div>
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
