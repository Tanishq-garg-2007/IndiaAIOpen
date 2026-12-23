import { useEffect, useImperativeHandle, useRef, useState, type Ref } from 'react';
import {
  Send,
  Loader2,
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
import { ChatTranscript } from './ChatTranscript';
import { ChatContextHeader } from './ChatContextHeader';
import { VoiceConsole } from './VoiceConsole';

export interface ChatPanelHandle {
  previewCart: () => Promise<void>;
  invalidatePreview: () => void;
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
            if (data.cart && !data.preview) {
              onCartChange(data.cart as unknown as CartState);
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
    invalidatePreview: () => {
      setActivePreviewId(null);
      setReconfirmationId(null);
    },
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
      {context && <ChatContextHeader context={context} />}

      {/* Messages area */}
      <ChatTranscript
        user={user}
        context={context}
        messages={messages}
        setMessages={setMessages}
        sendMessage={sendMessage}
        reconfirmationId={reconfirmationId}
        activePreviewId={activePreviewId}
        busy={busy}
        limitReached={limitReached}
        bottomRef={bottomRef}
      />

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
