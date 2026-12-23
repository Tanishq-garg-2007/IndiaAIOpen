import { useEffect, useRef, useState } from 'react';
import {
  UtensilsCrossed,
  BarChart3,
  Users,
  LogOut,
  ShieldCheck,
  Sparkles,
  Loader2,
  X,
  Check,
  Copy,
  MapPin,
  ChevronDown,
  SlidersHorizontal,
} from 'lucide-react';
import {
  createEvalToken,
  createGroupOrder,
  fetchCart,
  getMe,
  getToken,
  login,
  logout,
  setToken,
  signup,
  updateProfile,
} from './api';
import {
  CITIES,
  COMMON_ALLERGENS,
  type CartState,
  type ChatMessage,
  type DietType,
  type TurnTelemetry,
  type UserProfile,
} from './types';
import { ChatPanel, type ChatPanelHandle } from './components/ChatPanel';
import { CartSidebar } from './components/CartSidebar';
import { BenchmarkDrawer } from './components/BenchmarkDrawer';
import { GroupOrderPage } from './components/GroupOrderPage';

function getGroupCodeFromPath(): string | null {
  const match = window.location.pathname.match(/^\/group\/([^/]+)\/?$/);
  return match ? decodeURIComponent(match[1]) : null;
}

export default function App() {
  const [groupCode, setGroupCode] = useState<string | null>(getGroupCodeFromPath);
  const [user, setUser] = useState<UserProfile | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const [cart, setCart] = useState<CartState | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(() => crypto.randomUUID());
  const [latestTelemetry, setLatestTelemetry] = useState<TurnTelemetry | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const chatPanel = useRef<ChatPanelHandle | null>(null);
  const [shareModal, setShareModal] = useState<string | null>(null);
  const [copiedShare, setCopiedShare] = useState(false);

  useEffect(() => {
    const onPop = () => setGroupCode(getGroupCodeFromPath());
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  useEffect(() => {
    const token = getToken();
    if (!token) {
      setAuthLoading(false);
      return;
    }
    getMe()
      .then(async (u) => {
        setUser(u);
        try {
          const c = await fetchCart();
          setCart(c.cart);
        } catch {
          // ignore
        }
      })
      .catch(() => {
        setToken(null);
        setUser(null);
      })
      .finally(() => setAuthLoading(false));
  }, []);

  function navigate(path: string) {
    window.history.pushState({}, '', path);
    setGroupCode(getGroupCodeFromPath());
  }

  async function handleAuthenticated(newToken: string, profile?: UserProfile) {
    setToken(newToken);
    const u = profile ?? (await getMe());
    setUser(u);
    setMessages([]);
    setConversationId(crypto.randomUUID());
    try {
      const c = await fetchCart();
      setCart(c.cart);
    } catch {
      setCart(null);
    }
    const pendingGroup = sessionStorage.getItem('twiggy-return-to-group');
    if (pendingGroup) {
      sessionStorage.removeItem('twiggy-return-to-group');
      navigate(`/group/${encodeURIComponent(pendingGroup)}`);
    }
  }

  async function handleLogout() {
    try {
      await logout();
    } catch (error) {
      if (!(error instanceof Error && "status" in error && error.status === 401)) {
        alert("Could not sign out. Please try again.");
        return;
      }
    }
    setToken(null);
    setUser(null);
    setCart(null);
    setMessages([]);
    setConversationId(null);
  }

  async function handleCreateGroup() {
    try {
      const view = await createGroupOrder(cart?.restaurant_id ?? undefined);
      setShareModal(view.share_code);
    } catch (err) {
      alert(err instanceof Error ? err.message : 'Could not create group order');
    }
  }

  async function handlePreviewOrderFromSidebar() {
    setPreviewing(true);
    try {
      await chatPanel.current?.previewCart();
    } finally {
      setPreviewing(false);
    }
  }

  if (authLoading) {
    return (
      <div className="flex h-screen items-center justify-center bg-[#FAFAF8] text-sm text-stone-500">
        <Loader2 className="mr-2 h-5 w-5 animate-spin text-orange-500" /> Loading Twiggy…
      </div>
    );
  }

  if (groupCode) {
    return (
      <GroupOrderPage
        key={groupCode}
        shareCode={groupCode}
        user={user}
        onBackHome={() => navigate('/')}
        onSignIn={() => {
          sessionStorage.setItem('twiggy-return-to-group', groupCode);
          navigate('/');
        }}
        onCartImported={setCart}
      />
    );
  }

  if (!user) {
    return <AuthGate onAuthenticated={handleAuthenticated} />;
  }

  const shareUrl = shareModal ? `${window.location.origin}/group/${shareModal}` : '';

  return (
    <div className="flex h-screen flex-col bg-[#FAFAF8]">
      {/* Top Bar */}
      <header className="shrink-0 border-b border-stone-200 bg-white">
        <div className="mx-auto flex max-w-[1440px] items-center justify-between gap-2 px-4 py-2.5 sm:px-6">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-orange-500 to-amber-500 text-white shadow-sm">
              <UtensilsCrossed className="h-4.5 w-4.5" />
            </div>
            <div>
              <h1 className="text-base font-extrabold leading-none tracking-tight text-stone-900">
                Twiggy
              </h1>
              <span className="text-[10px] font-medium text-stone-400">
                AI Food Commerce · MCP Guarded
              </span>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <CityProfileSwitcher
              user={user}
              onUserUpdated={setUser}
              onOpenFullProfile={() => setProfileOpen(true)}
            />

            <button
              type="button"
              onClick={handleCreateGroup}
              className="inline-flex items-center gap-1.5 rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-xs font-semibold text-stone-700 transition hover:border-orange-300 hover:text-orange-600"
            >
              <Users className="h-3.5 w-3.5" />
              <span className="hidden md:inline">Group Order</span>
            </button>

            <button
              type="button"
              onClick={() => setDrawerOpen(true)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-xs font-semibold text-stone-700 transition hover:border-orange-300 hover:text-orange-600"
            >
              <BarChart3 className="h-3.5 w-3.5 text-orange-500" />
              <span className="hidden md:inline">Telemetry</span>
            </button>

            <button
              type="button"
              onClick={handleLogout}
              className="rounded-xl p-2 text-stone-400 transition hover:bg-stone-100 hover:text-stone-700"
              title="Sign out"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </div>
      </header>

      {/* Main Split Workspace */}
      <main className="mx-auto grid min-h-0 w-full max-w-[1440px] flex-1 grid-cols-1 gap-4 p-3 sm:p-4 lg:grid-cols-12">
        <div className="min-h-0 lg:col-span-8">
          <ChatPanel
            ref={chatPanel}
            user={user}
            messages={messages}
            setMessages={setMessages}
            conversationId={conversationId}
            setConversationId={setConversationId}
            onCartChange={setCart}
            onTelemetry={setLatestTelemetry}
          />
        </div>
        <div className="min-h-0 lg:col-span-4">
          <CartSidebar
            user={user}
            cart={cart}
            onCartChange={setCart}
            onPreviewOrder={handlePreviewOrderFromSidebar}
            previewing={previewing}
          />
        </div>
      </main>

      <BenchmarkDrawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        latestTelemetry={latestTelemetry}
      />

      {profileOpen && (
        <ProfileModal
          user={user}
          onClose={() => setProfileOpen(false)}
          onSaved={(updated) => {
            setUser(updated);
            setProfileOpen(false);
          }}
        />
      )}

      {shareModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-stone-900/40 p-4 backdrop-blur-[1px]">
          <div className="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl">
            <div className="flex items-center justify-between">
              <h3 className="flex items-center gap-2 text-base font-bold text-stone-900">
                <Users className="h-4.5 w-4.5 text-orange-500" /> Group Order Created
              </h3>
              <button
                type="button"
                onClick={() => setShareModal(null)}
                className="rounded-lg p-1 text-stone-400 hover:bg-stone-100 hover:text-stone-700"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <p className="mt-1.5 text-xs text-stone-500">
              Share this link with friends. Every dish added is guarded against the union of all
              members' allergens and strictest diet.
            </p>
            <div className="mt-3 flex items-center gap-2">
              <input
                readOnly
                value={shareUrl}
                className="flex-1 rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 font-mono text-xs text-stone-700"
              />
              <button
                type="button"
                onClick={() => {
                  void navigator.clipboard?.writeText(shareUrl);
                  setCopiedShare(true);
                  setTimeout(() => setCopiedShare(false), 1800);
                }}
                className="inline-flex items-center gap-1 rounded-xl bg-stone-900 px-3 py-2 text-xs font-semibold text-white hover:bg-stone-800"
              >
                {copiedShare ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
                Copy
              </button>
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShareModal(null)}
                className="rounded-xl border border-stone-200 px-3 py-2 text-xs font-medium text-stone-600 hover:bg-stone-50"
              >
                Close
              </button>
              <button
                type="button"
                onClick={() => {
                  const code = shareModal;
                  setShareModal(null);
                  navigate(`/group/${code}`);
                }}
                className="rounded-xl bg-orange-500 px-4 py-2 text-xs font-semibold text-white hover:bg-orange-600"
              >
                Open Group Page
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function AuthGate({
  onAuthenticated,
}: {
  onAuthenticated: (token: string, user?: UserProfile) => Promise<void>;
}) {
  const [mode, setMode] = useState<'demo' | 'login' | 'signup'>('demo');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Demo profile state
  const [city, setCity] = useState<string>('Bengaluru');
  const [diet, setDiet] = useState<DietType>('jain');
  const [allergens, setAllergens] = useState<string[]>(['peanut']);
  const [budget, setBudget] = useState(500);

  // Login/Signup state
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [name, setName] = useState('');
  const [signupAddress, setSignupAddress] = useState('');

  function toggleAllergen(a: string) {
    setAllergens((prev) => (prev.includes(a) ? prev.filter((x) => x !== a) : [...prev, a]));
  }

  async function handleDemo(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const res = await createEvalToken({ city, diet, allergens, budget });
      await onAuthenticated(res.token);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create demo profile');
    } finally {
      setBusy(false);
    }
  }

  async function handleAuth(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (mode === 'login') {
        const res = await login(email, password);
        await onAuthenticated(res.token, res.user);
      } else {
        const res = await signup({
          email,
          password,
          name: name || 'Twiggy User',
          address: signupAddress.trim(),
          city,
          diet,
          allergens,
          budget,
        });
        await onAuthenticated(res.token, res.user);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Authentication failed');
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-[#FAFAF8] p-4">
      <div className="w-full max-w-md rounded-3xl border border-stone-200 bg-white p-6 shadow-xl shadow-stone-900/5 sm:p-8">
        <div className="flex items-center gap-3">
          <div className="flex h-11 w-11 items-center justify-center rounded-2xl bg-gradient-to-br from-orange-500 to-amber-500 text-white shadow-md shadow-orange-500/20">
            <UtensilsCrossed className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-xl font-extrabold tracking-tight text-stone-900">Twiggy</h1>
            <p className="text-xs text-stone-500">AI food ordering with code-level safety guards</p>
          </div>
        </div>

        <div className="mt-6 grid grid-cols-3 rounded-xl bg-stone-100 p-1 text-xs font-semibold">
          {(['demo', 'login', 'signup'] as const).map((tab) => (
            <button
              key={tab}
              type="button"
              onClick={() => {
                setMode(tab);
                setError(null);
              }}
              className={`rounded-lg py-2 capitalize transition ${
                mode === tab ? 'bg-white text-stone-900 shadow-sm' : 'text-stone-500 hover:text-stone-800'
              }`}
            >
              {tab === 'demo' ? 'Demo Profile' : tab}
            </button>
          ))}
        </div>

        {mode === 'demo' ? (
          <form onSubmit={handleDemo} className="mt-5 space-y-4">
            <p className="text-xs text-stone-500">
              Launch an isolated judge/demo session immediately with custom dietary &amp; allergen
              guardrails via <code>/api/eval/token</code>.
            </p>
            <div className="grid grid-cols-2 gap-3">
              <CityField value={city} onChange={setCity} />
              <label className="text-xs font-medium text-stone-700">
                Diet
                <select
                  value={diet}
                  onChange={(e) => setDiet(e.target.value as DietType)}
                  className="mt-1 w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs outline-none focus:border-orange-400 focus:bg-white"
                >
                  <option value="jain">Jain</option>
                  <option value="veg">Veg</option>
                  <option value="eggetarian">Eggetarian</option>
                  <option value="nonveg">Non-veg</option>
                </select>
              </label>
            </div>

            <label className="block text-xs font-medium text-stone-700">
              Budget (₹)
              <input
                type="number"
                min={100}
                step={50}
                value={budget}
                onChange={(e) => setBudget(Number(e.target.value) || 500)}
                className="mt-1 w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs tabular-nums outline-none focus:border-orange-400 focus:bg-white"
              />
            </label>

            <div>
              <span className="text-xs font-medium text-stone-700">Block allergens:</span>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {COMMON_ALLERGENS.map((a) => {
                  const active = allergens.includes(a);
                  return (
                    <button
                      key={a}
                      type="button"
                      onClick={() => toggleAllergen(a)}
                      className={`rounded-full px-2.5 py-1 text-[11px] font-medium transition ${
                        active
                          ? 'bg-red-500 text-white shadow-sm'
                          : 'bg-stone-100 text-stone-600 hover:bg-stone-200'
                      }`}
                    >
                      {a}
                    </button>
                  );
                })}
              </div>
            </div>

            {error && <p className="rounded-xl bg-red-50 px-3 py-2 text-xs text-red-700">{error}</p>}

            <button
              type="submit"
              disabled={busy}
              className="flex w-full items-center justify-center gap-2 rounded-xl bg-orange-500 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-orange-600 disabled:opacity-50"
            >
              {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
              Launch Demo Session
            </button>
          </form>
        ) : (
          <form onSubmit={handleAuth} className="mt-5 space-y-3">
            {mode === 'signup' && (
              <>
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Full name"
                  required
                  className="w-full rounded-xl border border-stone-200 bg-stone-50 px-3.5 py-2.5 text-sm outline-none focus:border-orange-400 focus:bg-white"
                />
                <input
                  aria-label="Delivery address"
                  autoComplete="street-address"
                  value={signupAddress}
                  onChange={(e) => setSignupAddress(e.target.value)}
                  placeholder="Delivery address"
                  required
                  className="w-full rounded-xl border border-stone-200 bg-stone-50 px-3.5 py-2.5 text-sm"
                />
                <div className="grid grid-cols-2 gap-3">
                  <CityField value={city} onChange={setCity} />
                  <label className="text-xs font-medium text-stone-700">
                    Diet
                    <select
                      value={diet}
                      onChange={(e) => setDiet(e.target.value as DietType)}
                      className="mt-1 w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs outline-none focus:border-orange-400 focus:bg-white"
                    >
                      <option value="jain">Jain</option>
                      <option value="veg">Veg</option>
                      <option value="eggetarian">Eggetarian</option>
                      <option value="nonveg">Non-veg</option>
                    </select>
                  </label>
                </div>
              </>
            )}
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="Email address"
              required
              className="w-full rounded-xl border border-stone-200 bg-stone-50 px-3.5 py-2.5 text-sm outline-none focus:border-orange-400 focus:bg-white"
            />
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Password (min 6 chars)"
              minLength={6}
              required
              className="w-full rounded-xl border border-stone-200 bg-stone-50 px-3.5 py-2.5 text-sm outline-none focus:border-orange-400 focus:bg-white"
            />
            {error && <p className="rounded-xl bg-red-50 px-3 py-2 text-xs text-red-700">{error}</p>}
            <button
              type="submit"
              disabled={busy}
              className="flex w-full items-center justify-center gap-2 rounded-xl bg-stone-900 py-2.5 text-sm font-semibold text-white transition hover:bg-stone-800 disabled:opacity-50"
            >
              {busy && <Loader2 className="h-4 w-4 animate-spin" />}
              {mode === 'login' ? 'Sign In' : 'Create Account'}
            </button>
          </form>
        )}
      </div>
    </div>
  );
}

function ProfileModal({
  user,
  onClose,
  onSaved,
}: {
  user: UserProfile;
  onClose: () => void;
  onSaved: (u: UserProfile) => void;
}) {
  const [city, setCity] = useState(user.city);
  const [address, setAddress] = useState(user.address);
  const [diet, setDiet] = useState<DietType>(user.diet);
  const [allergens, setAllergens] = useState<string[]>(user.allergens);
  const [budget, setBudget] = useState(user.budget);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function toggleAllergen(a: string) {
    setAllergens((prev) => (prev.includes(a) ? prev.filter((x) => x !== a) : [...prev, a]));
  }

  async function handleSave(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      const updated = await updateProfile({ city, address, diet, allergens, budget });
      onSaved(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Save failed');
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-stone-900/40 p-4 backdrop-blur-[1px]">
      <form onSubmit={handleSave} className="w-full max-w-md rounded-2xl bg-white p-5 shadow-2xl">
        <div className="flex items-center justify-between">
          <h3 className="text-base font-bold text-stone-900">Safety &amp; Delivery Profile</h3>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1 text-stone-400 hover:bg-stone-100 hover:text-stone-700"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-4 space-y-3 text-xs">
          <div className="grid grid-cols-2 gap-3">
            <CityField value={city} onChange={setCity} />
            <label className="font-medium text-stone-700">
              Diet
              <select
                value={diet}
                onChange={(e) => setDiet(e.target.value as DietType)}
                className="mt-1 w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 outline-none focus:border-orange-400 focus:bg-white"
              >
                <option value="jain">Jain</option>
                <option value="veg">Veg</option>
                <option value="eggetarian">Eggetarian</option>
                <option value="nonveg">Non-veg</option>
              </select>
            </label>
          </div>
          <label className="block font-medium text-stone-700">
            Address
            <input
              value={address}
              onChange={(e) => setAddress(e.target.value)}
              className="mt-1 w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 outline-none focus:border-orange-400 focus:bg-white"
            />
          </label>
          <label className="block font-medium text-stone-700">
            Budget (₹)
            <input
              type="number"
              min={50}
              step={50}
              value={budget}
              onChange={(e) => setBudget(Number(e.target.value) || 500)}
              className="mt-1 w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 tabular-nums outline-none focus:border-orange-400 focus:bg-white"
            />
          </label>
          <div>
            <span className="font-medium text-stone-700">Allergens:</span>
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {COMMON_ALLERGENS.map((a) => {
                const active = allergens.includes(a);
                return (
                  <button
                    key={a}
                    type="button"
                    onClick={() => toggleAllergen(a)}
                    className={`rounded-full px-2.5 py-1 text-[11px] font-medium transition ${
                      active
                        ? 'bg-red-500 text-white'
                        : 'bg-stone-100 text-stone-600 hover:bg-stone-200'
                    }`}
                  >
                    {a}
                  </button>
                );
              })}
            </div>
          </div>
          {error && <p className="rounded-xl bg-red-50 px-3 py-2 text-red-700">{error}</p>}
        </div>

        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-stone-200 px-3 py-2 text-xs font-medium text-stone-600 hover:bg-stone-50"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={saving}
            className="rounded-xl bg-orange-500 px-4 py-2 text-xs font-semibold text-white hover:bg-orange-600 disabled:opacity-50"
          >
            {saving ? 'Saving…' : 'Save Changes'}
          </button>
        </div>
      </form>
    </div>
  );
}

function isSeededCity(city: string): boolean {
  return CITIES.some((c) => c.toLowerCase() === city.trim().toLowerCase());
}

function CityField({
  value,
  onChange,
}: {
  value: string;
  onChange: (city: string) => void;
}) {
  const matched = CITIES.find((c) => c.toLowerCase() === value.trim().toLowerCase());
  const [customMode, setCustomMode] = useState(!matched && Boolean(value.trim()));

  return (
    <div className="text-xs font-medium text-stone-700">
      <label className="block">
        City
        <select
          value={customMode ? '__custom__' : matched ?? CITIES[0]}
          onChange={(e) => {
            if (e.target.value === '__custom__') {
              setCustomMode(true);
              if (matched) onChange('');
            } else {
              setCustomMode(false);
              onChange(e.target.value);
            }
          }}
          className="mt-1 w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs outline-none focus:border-orange-400 focus:bg-white"
        >
          {CITIES.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
          <option value="__custom__">Other city…</option>
        </select>
      </label>
      {customMode && (
        <div className="mt-1.5 space-y-1">
          <input
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder="e.g. Podanur"
            className="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs outline-none focus:border-orange-400 focus:bg-white"
          />
          {value.trim() && !isSeededCity(value) && (
            <p className="text-[10px] leading-snug text-amber-700">
              Demo catalog currently has restaurants in {CITIES.join(', ')}.
            </p>
          )}
        </div>
      )}
    </div>
  );
}

function CityProfileSwitcher({
  user,
  onUserUpdated,
  onOpenFullProfile,
}: {
  user: UserProfile;
  onUserUpdated: (u: UserProfile) => void;
  onOpenFullProfile: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [customCity, setCustomCity] = useState('');
  const [savingCity, setSavingCity] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onClickOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    window.addEventListener('mousedown', onClickOutside);
    return () => window.removeEventListener('mousedown', onClickOutside);
  }, [open]);

  async function selectCity(nextCity: string) {
    const cleaned = nextCity.trim();
    if (!cleaned) return;
    setSavingCity(cleaned);
    setError(null);
    try {
      const updated = await updateProfile({ city: cleaned });
      onUserUpdated(updated);
      setCustomCity('');
      setOpen(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to change city');
    } finally {
      setSavingCity(null);
    }
  }

  return (
    <div ref={containerRef} className="relative">
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        className="inline-flex items-center gap-1.5 rounded-full border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs font-medium text-stone-700 transition hover:border-orange-300 hover:bg-orange-50 sm:px-3"
        title="Switch city or edit diet, allergens & budget"
        aria-expanded={open}
      >
        <MapPin className="h-3.5 w-3.5 shrink-0 text-orange-500" />
        <span className="max-w-[92px] truncate sm:max-w-none">{user.city}</span>
        <span className="hidden items-center gap-1.5 sm:inline-flex">
          <span className="text-stone-300">·</span>
          <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
          <span className="font-semibold text-emerald-700">{user.diet}</span>
          {user.allergens.length > 0 && (
            <>
              <span className="text-stone-300">·</span>
              <span className="text-red-600">no {user.allergens.join(', ')}</span>
            </>
          )}
          <span className="text-stone-300">·</span>
          <span className="tabular-nums">₹{Math.round(user.budget)}</span>
        </span>
        <ChevronDown className="h-3.5 w-3.5 shrink-0 text-stone-400" />
      </button>

      {open && (
        <div className="absolute right-0 z-40 mt-2 w-72 rounded-2xl border border-stone-200 bg-white p-3 shadow-xl">
          <div className="mb-2 flex items-center justify-between">
            <span className="text-[11px] font-bold uppercase tracking-wide text-stone-500">
              Switch City
            </span>
            <span className="text-[10px] text-stone-400">6 seeded cities</span>
          </div>

          <div className="grid grid-cols-2 gap-1.5">
            {CITIES.map((c) => {
              const active = user.city.toLowerCase() === c.toLowerCase();
              return (
                <button
                  key={c}
                  type="button"
                  disabled={savingCity !== null}
                  onClick={() => void selectCity(c)}
                  className={`flex items-center justify-between rounded-xl px-2.5 py-1.5 text-left text-xs font-medium transition ${
                    active
                      ? 'bg-orange-500 text-white shadow-sm'
                      : 'bg-stone-50 text-stone-700 hover:bg-orange-50 hover:text-orange-700'
                  }`}
                >
                  <span>{c}</span>
                  {savingCity === c ? (
                    <Loader2 className="h-3 w-3 animate-spin" />
                  ) : active ? (
                    <Check className="h-3 w-3" />
                  ) : null}
                </button>
              );
            })}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              void selectCity(customCity);
            }}
            className="mt-2.5 flex items-center gap-1.5"
          >
            <input
              value={customCity}
              onChange={(e) => setCustomCity(e.target.value)}
              placeholder="Other city (e.g. Podanur)"
              className="min-w-0 flex-1 rounded-xl border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs outline-none focus:border-orange-400 focus:bg-white"
            />
            <button
              type="submit"
              disabled={!customCity.trim() || savingCity !== null}
              className="rounded-xl bg-stone-900 px-2.5 py-1.5 text-xs font-semibold text-white transition hover:bg-stone-800 disabled:opacity-40"
            >
              Set
            </button>
          </form>

          {!isSeededCity(user.city) && (
            <p className="mt-2 rounded-lg bg-amber-50 px-2.5 py-1.5 text-[10px] leading-snug text-amber-800">
              <strong>{user.city}</strong> has no seeded restaurants yet. Pick one of the 6 cities above to browse menus.
            </p>
          )}

          {error && (
            <p className="mt-2 rounded-lg bg-red-50 px-2.5 py-1.5 text-[11px] text-red-700">
              {error}
            </p>
          )}

          <div className="mt-2.5 border-t border-stone-100 pt-2">
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                onOpenFullProfile();
              }}
              className="flex w-full items-center justify-center gap-1.5 rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs font-semibold text-stone-700 transition hover:border-orange-300 hover:bg-orange-50 hover:text-orange-700"
            >
              <SlidersHorizontal className="h-3.5 w-3.5" />
              Edit Diet, Allergens &amp; Budget ({user.diet} · ₹{Math.round(user.budget)})
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
