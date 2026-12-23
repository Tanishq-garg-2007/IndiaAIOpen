import { useState } from 'react';
import { CITIES } from '../types';

export function isSeededCity(city: string): boolean {
  return CITIES.some((c) => c.toLowerCase() === city.trim().toLowerCase());
}

export function CityField({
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
