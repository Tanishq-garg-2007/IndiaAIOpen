import { Clock, CloudRain, Sun } from 'lucide-react';
import type { ContextSuggestionsResponse } from '../types';

export function ChatContextHeader({ context }: { context: ContextSuggestionsResponse }) {
  const weatherIcon =
    context?.weather.condition === 'rainy' ? (
      <CloudRain className="h-3.5 w-3.5 text-sky-500" />
    ) : (
      <Sun className="h-3.5 w-3.5 text-amber-500" />
    );
  return (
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
  );
}
