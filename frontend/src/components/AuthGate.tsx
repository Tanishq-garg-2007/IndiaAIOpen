import { useState } from 'react';
import { Loader2, Sparkles, UtensilsCrossed } from 'lucide-react';
import { createEvalToken, login, signup } from '../api';
import { COMMON_ALLERGENS, type DietType, type UserProfile } from '../types';
import { CityField } from './CityField';

export function AuthGate({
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
