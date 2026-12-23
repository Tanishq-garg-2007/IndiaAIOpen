import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, Loader2, MapPin, ShieldCheck, SlidersHorizontal } from 'lucide-react';
import { updateProfile } from '../api';
import { CITIES, type UserProfile } from '../types';
import { isSeededCity } from './CityField';

export function CityProfileSwitcher({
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
