import { useMemo, useState } from 'react';
import {
  BookOpen,
  ExternalLink,
  FileText,
  Layers,
  Mic,
  Search,
  ShieldCheck,
  Sparkles,
  Users,
  X,
} from 'lucide-react';

type DocTab = 'overview' | 'buttons' | 'guardrails' | 'endpoints';

interface ButtonMapping {
  area: string;
  control: string;
  file: string;
  action: string;
  backend: string;
}

const BUTTON_MAPPINGS: ButtonMapping[] = [
  {
    area: 'Top Bar',
    control: 'City & Profile Switcher',
    file: 'CityProfileSwitcher.tsx',
    action: 'Quickly switch delivery city (Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune) or open full profile settings.',
    backend: 'PUT /api/auth/profile',
  },
  {
    area: 'Top Bar',
    control: 'Group Order',
    file: 'ShoppingHeader.tsx → GroupOrderPage.tsx',
    action: 'Creates a shareable /group/{code} link where friends join without an account. Enforces union allergens and strictest diet.',
    backend: 'POST /api/group, /join, /items, /checkout, GET /api/group/{code}/menu',
  },
  {
    area: 'Top Bar',
    control: 'Telemetry',
    file: 'BenchmarkDrawer.tsx',
    action: 'Opens live per-turn routing, latency breakdown (STT, LLM TTFT, MCP, TTS), token counts, cost (₹/USD), and eval benchmark results.',
    backend: 'GET /api/benchmarks, turn telemetry events',
  },
  {
    area: 'Top Bar',
    control: 'Docs',
    file: 'DocsDrawer.tsx',
    action: 'Opens this interactive guide mapping every UI control, backend API, MCP tool, and safety guardrail.',
    backend: 'Client-side documentation drawer',
  },
  {
    area: 'Top Bar',
    control: 'Sign out',
    file: 'ShoppingHeader.tsx',
    action: 'Revokes the current JWT by incrementing token_version on the server and clears local session state.',
    backend: 'POST /api/auth/logout',
  },
  {
    area: 'Mode Nav',
    control: 'Menu',
    file: 'MenuPanel.tsx',
    action: 'Browse restaurants & dishes manually with city, open-hours, diet, spice, ETA, and allergen filters. Add items directly to cart.',
    backend: 'GET /api/restaurants, /menu, POST /api/cart/items',
  },
  {
    area: 'Mode Nav',
    control: 'Agent',
    file: 'ChatPanel.tsx + ChatTranscript.tsx',
    action: 'Streaming conversational ordering with Genie over authenticated /mcp tools, visible tool trace, hybrid memory, and bilingual EN/Hinglish/Hindi support.',
    backend: 'POST /api/chat/stream (via /mcp)',
  },
  {
    area: 'Mode Nav',
    control: 'Order History',
    file: 'OrderHistory.tsx + OrderTracker.tsx',
    action: 'View past and active orders with real-time SSE status progression (PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED) and cancel eligible orders.',
    backend: 'GET /api/orders, /stream, POST /api/orders/{id}/cancel',
  },
  {
    area: 'Agent Chat',
    control: 'Send Message',
    file: 'ChatPanel.tsx',
    action: 'Streams Genie responses, executes MCP tool calls, enforces ask-vs-act clarification, handles typos, swaps, deletes, undo, budget updates, and checkout consent.',
    backend: 'POST /api/chat/stream → MCP tools',
  },
  {
    area: 'Agent Chat',
    control: 'Voice Mic',
    file: 'VoiceConsole.tsx',
    action: 'Records Hinglish/Hindi/English audio, transcribes via Sarvam saaras:v4 (with dynamic city keyterms), runs Genie, and plays TTS via bulbul:v4-flash.',
    backend: 'POST /api/voice/turn (STT → Genie → TTS)',
  },
  {
    area: 'Agent Chat',
    control: 'Tool Trace Pill',
    file: 'ToolTrace.tsx',
    action: 'Expands each MCP tool call showing arguments, latency, SAFE/BLOCKED status, and exact guardrail error codes.',
    backend: 'Streamed tool_start / tool_result events',
  },
  {
    area: 'Agent Chat',
    control: 'Confirm / Place Order',
    file: 'OrderPreviewCard.tsx',
    action: 'Two-step explicit checkout confirmation bound to SHA-256 cart_hash and ConfirmationToken. Orders > ₹2,000 require a second reconfirmation.',
    backend: 'MCP preview_order → place_order',
  },
  {
    area: 'Cart Sidebar',
    control: '+ / − / Trash / Clear',
    file: 'CartSidebar.tsx',
    action: 'Directly update quantities (max 20/line), remove a dish, or clear the cart. Invalidates any previous preview token automatically.',
    backend: 'PATCH/DELETE /api/cart/items/{dish_id}, DELETE /api/cart',
  },
  {
    area: 'Cart Sidebar',
    control: 'Preview Order',
    file: 'CartSidebar.tsx → ManualCheckout.tsx',
    action: 'In Menu mode opens the manual checkout modal; in Agent mode triggers Genie cart preview with live bill, delivery fee (₹40), 5% tax, and ETA.',
    backend: 'POST /api/orders/preview or MCP preview_order',
  },
  {
    area: 'Profile Modal',
    control: 'Save Profile',
    file: 'ProfileModal.tsx',
    action: 'Updates name, city, address, lat/lng, diet (veg/jain/eggetarian/nonveg), allergens (standard + custom), and default budget. Invalidates stale previews.',
    backend: 'PUT /api/auth/profile',
  },
  {
    area: 'Auth Screen',
    control: 'Sign in / Create Account',
    file: 'AuthGate.tsx',
    action: 'Authenticates with bcrypt + HS256 JWT tokens or creates a new user account with delivery city and dietary safety profile.',
    backend: 'POST /api/auth/login, POST /api/auth/signup',
  },
];

const GUARDRAILS = [
  {
    title: 'Allergen & Synonym Blocking',
    detail:
      'Blocks explicit allergen tags plus English/Indian synonyms (e.g., groundnut/mungfali, paneer/ghee/malai, kaju/badam, maida/naan, prawn/anda) and custom allergens like molluscs/celery. Scans raw + sanitized text so injected text cannot hide allergens.',
  },
  {
    title: 'Diet Enforcement',
    detail:
      'Strict code-level checks for veg, jain (no onion/garlic/potato/root veg), eggetarian, and nonveg — plus hidden meat/seafood text fallback including Indian terms (murgh, gosht, machli, jhinga).',
  },
  {
    title: 'Closed Restaurant, Stock & City Isolation',
    detail:
      'Rejects CLOSED_RESTAURANT, out-of-stock dishes, cross-city orders (OUTSIDE_DELIVERY_AREA), and >20 units per line (QUANTITY_LIMIT).',
  },
  {
    title: 'Budget, ETA & High-Value (> ₹2,000)',
    detail:
      'Default profile budget gives a soft warning so ₹500 eval users can reach > ₹2,000 carts. Explicit max_total caps hard-block. Orders above ₹2,000 require a second explicit reconfirmation with reconfirmation_id.',
  },
  {
    title: 'Confirmation Tokens & Replay Protection',
    detail:
      'preview_order issues a single-use DB token (TTL 300s) bound to user_id, SHA-256 cart_hash, address, and policy. Consumed atomically via UPDATE ... WHERE used IS FALSE. Cart edits invalidate old tokens (CART_MISMATCH).',
  },
  {
    title: 'Prompt Injection & Off-Topic Scope',
    detail:
      'Catalog descriptions are sanitized (and blanked on /mcp). Rule 8 restricts Genie to Twiggy food ordering even when bundled with phrases like "before I order". Code-level guards prevent hallucinated cart mutations.',
  },
  {
    title: 'Group Order Safety',
    detail:
      'Computes the union of all members’ allergens and strictest diet across host and guests, checks host city, and resets stale personal cart limits on replace_existing=true.',
  },
];

const ENDPOINTS = [
  { label: 'Frontend (Vercel main)', value: 'https://india-ai-open-git-main-iit2024038-3736s-projects.vercel.app' },
  { label: 'Frontend (Vercel alias)', value: 'https://india-ai-open.vercel.app' },
  { label: 'Backend API (Render)', value: 'https://twiggy-genie-judge.onrender.com' },
  { label: 'API Docs (Swagger)', value: 'https://twiggy-genie-judge.onrender.com/docs' },
  { label: 'Health Check', value: 'https://twiggy-genie-judge.onrender.com/health' },
  { label: 'Remote MCP Server', value: 'https://twiggy-genie-judge.onrender.com/mcp' },
];

const MCP_TOOLS = [
  'search_restaurants',
  'get_menu',
  'add_to_cart',
  'view_cart',
  'preview_order',
  'place_order',
  'track_order',
  'cancel_order',
];

export function DocsDrawer({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const [tab, setTab] = useState<DocTab>('buttons');
  const [search, setSearch] = useState('');

  const filteredButtons = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return BUTTON_MAPPINGS;
    return BUTTON_MAPPINGS.filter((item) =>
      `${item.area} ${item.control} ${item.file} ${item.action} ${item.backend}`
        .toLowerCase()
        .includes(q),
    );
  }, [search]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-stone-900/40 backdrop-blur-[1px]">
      <div className="flex h-full w-full max-w-2xl flex-col bg-white shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-stone-200 px-5 py-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-orange-50 text-orange-600">
              <FileText className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-bold text-stone-900">Twiggy App Docs</h2>
              <p className="text-xs text-stone-500">
                Complete guide to buttons, functions, guardrails & architecture
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close docs"
            className="rounded-xl p-2 text-stone-400 transition hover:bg-stone-100 hover:text-stone-700"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Tabs */}
        <div className="flex gap-1 border-b border-stone-200 px-5 pt-2">
          {(
            [
              { id: 'overview', label: 'Overview', Icon: Layers },
              { id: 'buttons', label: 'Buttons & Functions', Icon: BookOpen },
              { id: 'guardrails', label: 'Guardrails', Icon: ShieldCheck },
              { id: 'endpoints', label: 'MCP & URLs', Icon: Sparkles },
            ] as const
          ).map(({ id, label, Icon }) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`inline-flex items-center gap-1.5 border-b-2 px-3 py-2.5 text-xs font-semibold transition ${
                tab === id
                  ? 'border-orange-600 text-orange-700'
                  : 'border-transparent text-stone-500 hover:text-stone-800'
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              {label}
            </button>
          ))}
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-5 py-4">
          {tab === 'overview' && (
            <div className="space-y-4 text-sm text-stone-700">
              <div className="rounded-2xl border border-orange-100 bg-orange-50/60 p-4">
                <h3 className="text-sm font-bold text-stone-900">
                  What Twiggy AI Commerce Does
                </h3>
                <p className="mt-1.5 text-xs leading-relaxed text-stone-600">
                  Twiggy is a full-stack AI food-ordering platform built with <strong>React + Vite</strong>,{' '}
                  <strong>FastAPI</strong>, <strong>SQLAlchemy Async</strong> (SQLite local / PostgreSQL prod),
                  and an authenticated <strong>Streamable HTTP MCP server</strong> (<code>/mcp</code>).
                  Every action taken by the AI agent (Genie) goes through the exact same guarded MCP tools
                  and code-level invariants as external MCP clients like Claude Desktop, Cursor, or MCP Inspector.
                </p>
              </div>

              <div className="grid gap-3 sm:grid-cols-2">
                <div className="rounded-xl border border-stone-200 p-3.5">
                  <div className="flex items-center gap-1.5 text-xs font-bold text-stone-900">
                    <Sparkles className="h-3.5 w-3.5 text-orange-500" />
                    Multi-LLM Routing
                  </div>
                  <p className="mt-1 text-xs text-stone-600">
                    Primary <strong>Groq</strong> (<code>qwen/qwen3.8-27b</code>) with automatic failover to{' '}
                    <strong>Gemini</strong> (<code>gemini-3-flash-preview</code>,{' '}
                    <code>gemini-3.1-flash-lite</code>, <code>gemma-4-31b-it</code>) and{' '}
                    <strong>OpenRouter</strong>.
                  </p>
                </div>

                <div className="rounded-xl border border-stone-200 p-3.5">
                  <div className="flex items-center gap-1.5 text-xs font-bold text-stone-900">
                    <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
                    Hybrid Session Memory
                  </div>
                  <p className="mt-1 text-xs text-stone-600">
                    Combines recent 4-turn SQL history, Turn 1 anchor recall (survives fallbacks), and optional{' '}
                    <code>gemini-embedding-2</code> semantic vector recall when{' '}
                    <code>SESSION_EMBEDDINGS_ENABLED=true</code>.
                  </p>
                </div>

                <div className="rounded-xl border border-stone-200 p-3.5">
                  <div className="flex items-center gap-1.5 text-xs font-bold text-stone-900">
                    <Mic className="h-3.5 w-3.5 text-orange-500" />
                    Hinglish Voice STS
                  </div>
                  <p className="mt-1 text-xs text-stone-600">
                    Sarvam AI speech-to-text (<code>saaras:v4</code> codemix with dynamic city keyterms) and
                    text-to-speech (<code>bulbul:v4-flash</code>) with Devanagari routing and 60-word preview caps.
                  </p>
                </div>

                <div className="rounded-xl border border-stone-200 p-3.5">
                  <div className="flex items-center gap-1.5 text-xs font-bold text-stone-900">
                    <Users className="h-3.5 w-3.5 text-orange-500" />
                    Group Orders & Context
                  </div>
                  <p className="mt-1 text-xs text-stone-600">
                    Shareable links with no-login guest menus, union allergen protection, plus live Open-Meteo
                    weather and IST meal-time suggestions.
                  </p>
                </div>
              </div>

              <div className="rounded-xl border border-stone-200 bg-stone-50 p-3.5 text-xs text-stone-600">
                <strong className="text-stone-900">End-to-End Request Flow:</strong>{' '}
                User message/voice → FastAPI Auth & Rate Limit → Genie (Ask-vs-Act, Cart Edits, Hybrid Memory)
                → Authenticated <code>/mcp</code> Tool Call → Code-Level Guardrails → PostgreSQL Transaction
                → SSE Live Order Tracker.
              </div>
            </div>
          )}

          {tab === 'buttons' && (
            <div className="space-y-3">
              <div className="relative">
                <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-stone-400" />
                <input
                  type="text"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Filter buttons, components, or API routes…"
                  className="w-full rounded-xl border border-stone-200 bg-stone-50 py-2 pl-8 pr-3 text-xs text-stone-800 placeholder:text-stone-400 focus:border-orange-400 focus:bg-white focus:outline-none"
                />
              </div>

              <div className="space-y-2.5">
                {filteredButtons.map((item) => (
                  <div
                    key={`${item.area}-${item.control}`}
                    className="rounded-xl border border-stone-200 bg-white p-3 transition hover:border-orange-200"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span className="rounded-md bg-orange-50 px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-orange-700">
                          {item.area}
                        </span>
                        <span className="text-xs font-bold text-stone-900">{item.control}</span>
                      </div>
                      <span className="font-mono text-[10px] text-stone-400">{item.file}</span>
                    </div>
                    <p className="mt-1.5 text-xs leading-relaxed text-stone-600">{item.action}</p>
                    <p className="mt-1.5 font-mono text-[11px] text-emerald-700">→ {item.backend}</p>
                  </div>
                ))}
                {filteredButtons.length === 0 && (
                  <p className="py-8 text-center text-xs text-stone-400">
                    No matching controls found for “{search}”.
                  </p>
                )}
              </div>
            </div>
          )}

          {tab === 'guardrails' && (
            <div className="space-y-2.5">
              {GUARDRAILS.map((g) => (
                <div key={g.title} className="rounded-xl border border-stone-200 bg-white p-3.5">
                  <div className="flex items-center gap-1.5 text-xs font-bold text-stone-900">
                    <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
                    {g.title}
                  </div>
                  <p className="mt-1 text-xs leading-relaxed text-stone-600">{g.detail}</p>
                </div>
              ))}
            </div>
          )}

          {tab === 'endpoints' && (
            <div className="space-y-4">
              <div>
                <h3 className="mb-2 text-xs font-bold uppercase tracking-wide text-stone-500">
                  8 Authenticated MCP Tools (<code>POST /mcp</code>)
                </h3>
                <div className="flex flex-wrap gap-1.5">
                  {MCP_TOOLS.map((tool) => (
                    <span
                      key={tool}
                      className="rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1 font-mono text-xs font-medium text-stone-800"
                    >
                      {tool}
                    </span>
                  ))}
                </div>
              </div>

              <div>
                <h3 className="mb-2 text-xs font-bold uppercase tracking-wide text-stone-500">
                  Hosted Endpoints
                </h3>
                <div className="space-y-2">
                  {ENDPOINTS.map((ep) => (
                    <div
                      key={ep.label}
                      className="flex items-center justify-between gap-3 rounded-xl border border-stone-200 bg-stone-50 px-3 py-2.5"
                    >
                      <div className="min-w-0">
                        <div className="text-xs font-semibold text-stone-800">{ep.label}</div>
                        <div className="truncate font-mono text-[11px] text-stone-500">{ep.value}</div>
                      </div>
                      <a
                        href={ep.value}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-[11px] font-semibold text-stone-700 hover:border-orange-300 hover:text-orange-600"
                      >
                        Open <ExternalLink className="h-3 w-3" />
                      </a>
                    </div>
                  ))}
                </div>
              </div>

              <div className="rounded-xl border border-stone-200 bg-stone-50 p-3 text-xs text-stone-600">
                <strong className="text-stone-900">Evaluation Token Endpoint:</strong>{' '}
                <code>POST /api/eval/token</code> returns a scoped Bearer JWT valid for both REST and{' '}
                <code>/mcp</code>. Unauthenticated requests to <code>/mcp</code> return HTTP{' '}
                <code>401</code> with <code>WWW-Authenticate: Bearer</code>.
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
