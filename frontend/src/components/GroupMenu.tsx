import { Loader2, Plus, Store } from 'lucide-react';
import type { DishItem, RestaurantSummary } from '../types';

export function GroupMenu({
  selectedRest, restaurantLocked, hasAuth, restaurants, menuLoading, dishes, addingId,
  onChangeRestaurant, onSignIn, openRestaurant, handleAddDish,
}: {
  selectedRest: RestaurantSummary | null;
  restaurantLocked: boolean;
  hasAuth: boolean;
  restaurants: RestaurantSummary[];
  menuLoading: boolean;
  dishes: DishItem[];
  addingId: string | null;
  onChangeRestaurant: () => void;
  onSignIn: () => void;
  openRestaurant: (restaurant: RestaurantSummary) => Promise<void>;
  handleAddDish: (dish: DishItem) => Promise<void>;
}) {
  return (
    <div className="lg:col-span-2 rounded-2xl border border-stone-200 bg-white p-4 shadow-sm">
      <div className="mb-3 flex items-center justify-between">
        <h2 className="flex items-center gap-2 text-sm font-bold text-stone-900">
          <Store className="h-4 w-4 text-orange-500" />
          {selectedRest ? selectedRest.name : 'Pick a Restaurant'}
        </h2>
        {selectedRest && !restaurantLocked && (
          <button
            type="button"
            onClick={onChangeRestaurant}
            className="text-xs font-medium text-orange-600 hover:underline"
          >
            Change restaurant
          </button>
        )}
      </div>

      {!hasAuth ? (
        <div className="rounded-xl border border-dashed border-stone-200 p-6 text-center text-xs text-stone-500">
          Sign in or create a demo profile on the main page to browse restaurants and add dishes.
          <button
            type="button"
            onClick={onSignIn}
            className="ml-2 font-semibold text-orange-600 underline"
          >
            Go to Home
          </button>
        </div>
      ) : !selectedRest ? (
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
          {restaurants.map((r) => (
            <button
              key={r.id}
              type="button"
              onClick={() => void openRestaurant(r)}
              className="rounded-xl border border-stone-200 p-3 text-left transition hover:border-orange-300"
            >
              <div className="text-sm font-semibold text-stone-900">{r.name}</div>
              <div className="text-xs text-stone-500">
                {r.cuisine} · {r.eta_min} min · avg ₹{r.avg_price.toFixed(0)}
              </div>
            </button>
          ))}
        </div>
      ) : menuLoading ? (
        <div className="flex items-center justify-center py-10 text-xs text-stone-500">
          <Loader2 className="mr-2 h-4 w-4 animate-spin text-orange-500" /> Loading menu…
        </div>
      ) : (
        <div className="space-y-2">
          {dishes.map((d) => (
            <div
              key={d.id}
              className="flex items-center justify-between gap-3 rounded-xl border border-stone-100 bg-stone-50/50 px-3 py-2.5"
            >
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-1.5 text-xs font-semibold text-stone-900">
                  <span>{d.name}</span>
                  {d.jain_friendly && (
                    <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] text-emerald-700">
                      Jain
                    </span>
                  )}
                  {d.allergens.map((a) => (
                    <span
                      key={a}
                      className="rounded-full bg-red-50 px-1.5 py-0.5 text-[10px] font-medium text-red-700"
                    >
                      {a}
                    </span>
                  ))}
                </div>
                <div className="tabular-nums text-[11px] text-stone-500">
                  ₹{d.price.toFixed(0)} · {d.category}
                </div>
              </div>
              <button
                type="button"
                onClick={() => void handleAddDish(d)}
                disabled={addingId === d.id}
                className="inline-flex shrink-0 items-center gap-1 rounded-lg bg-orange-500 px-3 py-1.5 text-xs font-semibold text-white hover:bg-orange-600 disabled:opacity-40"
              >
                <Plus className="h-3.5 w-3.5" /> Add
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
