import { useState } from 'react';
import { X } from 'lucide-react';
import { updateProfile } from '../api';
import { COMMON_ALLERGENS, type DietType, type UserProfile } from '../types';
import { CityField } from './CityField';

export function ProfileModal({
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
