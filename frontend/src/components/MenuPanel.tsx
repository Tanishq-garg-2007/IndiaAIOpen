import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, ArrowRight, Clock3, Loader2, MapPin, Search, Star, Store } from 'lucide-react';
import { addCartItem, fetchMenu, fetchRestaurants, getToken } from '../api';
import type { CartState, DishItem, RestaurantSummary, UserProfile } from '../types';

interface MenuPanelProps {
  user: UserProfile;
  cart: CartState | null;
  onCartChange: (cart: CartState) => void;
}

export function MenuPanel({ user, cart, onCartChange }: MenuPanelProps) {
  const [search, setSearch] = useState('');
  const [query, setQuery] = useState('');
  const [menuQuery, setMenuQuery] = useState('');
  const [restaurants, setRestaurants] = useState<RestaurantSummary[]>([]);
  const [selected, setSelected] = useState<RestaurantSummary | null>(null);
  const [dishes, setDishes] = useState<DishItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [reload, setReload] = useState(0);
  const [adding, setAdding] = useState(false);
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(null);
  const [switchDish, setSwitchDish] = useState<{ dish: DishItem; cartHash: string | undefined } | null>(null);
  const panel = useRef<HTMLElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setLoadError('');
    if (selected) setDishes([]);
    else setRestaurants([]);

    const load = selected
      ? fetchMenu(selected.id, { limit: 50, signal: controller.signal }).then((menu) => {
          if (!controller.signal.aborted) setDishes(menu.dishes);
        })
      : fetchRestaurants({ city: user.city, query, only_open: false, limit: 50, signal: controller.signal }).then((catalog) => {
          if (!controller.signal.aborted) {
            setRestaurants(catalog.restaurants.sort((a, b) =>
              Number(b.is_open) - Number(a.is_open) || a.distance_km - b.distance_km || b.rating - a.rating));
          }
        });
    void load.catch((error: unknown) => {
      if (!controller.signal.aborted) setLoadError(error instanceof Error ? error.message : 'The menu could not load.');
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [selected, user.city, query, reload]);

  function selectRestaurant(restaurant: RestaurantSummary | null) {
    setSelected(restaurant);
    setMenuQuery('');
    setNotice(null);
    setSwitchDish(null);
    panel.current?.scrollTo(0, 0);
  }

  async function addDish(dish: DishItem, replace = false) {
    setNotice(null);
    if (replace && switchDish?.cartHash !== cart?.cart_hash) {
      setSwitchDish(null);
      setNotice({ text: 'Your cart changed. Review it before switching restaurants.', error: true });
      return;
    }
    setAdding(true);
    const token = getToken();
    try {
      const result = await addCartItem(dish.id, 1, replace);
      if (token !== getToken()) return;
      if (result.ok && result.cart) {
        onCartChange(result.cart);
        setSwitchDish(null);
        setNotice({ text: `${dish.name} added to your cart.`, error: false });
      } else if (!replace && result.error?.code === 'CART_MISMATCH') {
        setSwitchDish({ dish, cartHash: cart?.cart_hash });
      } else {
        setNotice({ text: result.error?.message ?? 'This dish could not be added.', error: true });
      }
    } catch (error) {
      setNotice({ text: error instanceof Error ? error.message : 'This dish could not be added.', error: true });
    } finally {
      setAdding(false);
    }
  }

  const filter = menuQuery.trim().toLowerCase();
  const visibleDishes = dishes.filter((dish) => `${dish.name} ${dish.category}`.toLowerCase().includes(filter));
  const groupedDishes = new Map<string, DishItem[]>();
  for (const dish of visibleDishes) {
    const category = dish.category || 'Menu';
    groupedDishes.set(category, [...(groupedDishes.get(category) ?? []), dish]);
  }

  return (
    <section ref={panel} aria-labelledby="menu-title" className="h-full overflow-y-auto rounded-2xl border border-stone-200 bg-white">
      <header className="border-b border-orange-100 bg-orange-50 px-5 py-6 sm:px-8">
        {selected && (
          <button type="button" onClick={() => selectRestaurant(null)} disabled={adding}
            className="mb-4 inline-flex items-center gap-2 text-sm font-semibold text-orange-800 hover:underline disabled:opacity-50">
            <ArrowLeft className="h-4 w-4" /> All restaurants
          </button>
        )}
        <p className="mb-2 flex items-center gap-1.5 text-sm font-medium text-orange-800">
          <MapPin className="h-4 w-4" /> {user.city}
        </p>
        <h2 id="menu-title" className="text-2xl font-bold tracking-tight text-stone-950 sm:text-3xl">
          {selected?.name ?? 'Restaurants near you'}
        </h2>
        {selected && <RestaurantFacts restaurant={selected} />}
        {selected ? (
          <label className="relative mt-4 block max-w-lg">
            <Search aria-hidden className="absolute left-3 top-3 h-4 w-4 text-stone-500" />
            <input aria-label="Search this menu" placeholder="Search this menu" value={menuQuery}
              onChange={(event) => setMenuQuery(event.target.value)}
              className="w-full rounded-xl border border-orange-200 bg-white py-2.5 pl-9 pr-3 text-sm outline-orange-500" />
          </label>
        ) : (
          <form className="mt-4 flex max-w-xl gap-2" onSubmit={(event) => { event.preventDefault(); setQuery(search.trim()); }}>
            <label className="relative min-w-0 flex-1">
              <Search aria-hidden className="absolute left-3 top-3 h-4 w-4 text-stone-500" />
              <input aria-label="Search restaurants or dishes" placeholder="Search restaurants or dishes" value={search}
                onChange={(event) => { setSearch(event.target.value); if (!event.target.value.trim()) setQuery(''); }}
                className="w-full rounded-xl border border-orange-200 bg-white py-2.5 pl-9 pr-3 text-sm outline-orange-500" />
            </label>
            <button className="rounded-xl bg-stone-900 px-4 text-sm font-semibold text-white hover:bg-stone-800">Search</button>
          </form>
        )}
      </header>

      <div className="p-5 sm:px-8">
        {notice && <p role={notice.error ? 'alert' : 'status'} className={`mb-4 rounded-xl px-4 py-3 text-sm ${notice.error ? 'bg-red-50 text-red-800' : 'bg-emerald-50 text-emerald-800'}`}>{notice.text}</p>}
        {switchDish && (
          <div role="alert" className="mb-4 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-950">
            <p>Your cart contains items from {cart?.restaurant_name ?? 'another restaurant'}. Switch to {switchDish.dish.restaurant_name} and start a fresh cart?</p>
            <div className="mt-3 flex flex-wrap gap-2">
              <button onClick={() => setSwitchDish(null)} disabled={adding} className="rounded-lg border border-amber-300 px-3 py-1.5">Keep cart</button>
              <button onClick={() => void addDish(switchDish.dish, true)} disabled={adding} className="rounded-lg bg-orange-700 px-3 py-1.5 font-semibold text-white">Switch restaurant</button>
            </div>
          </div>
        )}
        {loading ? (
          <p role="status" className="flex items-center gap-2 py-10 text-sm text-stone-600"><Loader2 className="h-4 w-4 animate-spin" /> Loading {selected ? 'menu' : 'restaurants'}…</p>
        ) : loadError ? (
          <div role="alert" className="rounded-xl bg-red-50 p-4 text-sm text-red-800">
            {loadError} <button onClick={() => setReload((value) => value + 1)} className="font-semibold underline">Try again</button>
          </div>
        ) : selected ? (
          groupedDishes.size === 0 ? <p className="py-8 text-sm text-stone-600">No dishes match this search.</p> :
            <div className="space-y-6">
              {Array.from(groupedDishes, ([category, items]) => (
                <section key={category}>
                  <h3 className="mb-3 text-lg font-bold text-stone-900">{category}</h3>
                  <ul className="divide-y divide-stone-100 rounded-xl border border-stone-200">
                    {items.map((dish) => {
                      const available = selected.is_open && dish.in_stock;
                      const quantity = cart?.items.find((line) => line.dish_id === dish.id)?.quantity;
                      return (
                        <li key={dish.id} className="flex items-start justify-between gap-3 p-4">
                          <div>
                            <p className="text-xs font-medium text-stone-600">{dish.contains_egg ? 'Contains egg' : dish.is_veg ? 'Veg' : 'Non-veg'}{dish.jain_friendly ? ' · Jain-friendly' : ''}</p>
                            <p className="mt-1 font-semibold text-stone-950">{dish.name}</p>
                            <p className="mt-1 text-sm font-semibold text-stone-700">₹{dish.price.toFixed(2)}</p>
                            {dish.allergens.length > 0 && <p className="mt-1 text-xs text-stone-500">Contains {dish.allergens.join(', ')}</p>}
                          </div>
                          <div className="shrink-0 text-right">
                            <button type="button" aria-label={`Add ${dish.name}`} disabled={!available || adding}
                              onClick={() => void addDish(dish)}
                              className="rounded-lg border border-orange-200 bg-orange-50 px-3 py-2 text-xs font-bold text-orange-800 hover:bg-orange-100 disabled:border-stone-200 disabled:bg-stone-100 disabled:text-stone-500">
                              {available ? 'Add +' : selected.is_open ? 'Sold out' : 'Closed'}
                            </button>
                            {quantity && <p className="mt-1 text-xs text-stone-500">{quantity} in cart</p>}
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </section>
              ))}
            </div>
        ) : restaurants.length === 0 ? (
          <p className="py-8 text-sm text-stone-600">{query ? `No matches for “${query}” in ${user.city}.` : `No restaurants are listed in ${user.city} yet.`}</p>
        ) : (
          <ul className="grid gap-3 sm:grid-cols-2">
            {restaurants.map((restaurant) => (
              <li key={restaurant.id}>
                <button type="button" onClick={() => selectRestaurant(restaurant)}
                  className="group flex h-full w-full items-start gap-3 rounded-xl border border-stone-200 p-4 text-left transition hover:border-orange-300 hover:bg-orange-50/60 focus-visible:outline-orange-500">
                  <span className="rounded-lg bg-orange-50 p-2 text-orange-700"><Store className="h-5 w-5" /></span>
                  <span className="min-w-0 flex-1">
                    <span className="block font-semibold text-stone-950">{restaurant.name}</span>
                    <RestaurantFacts restaurant={restaurant} />
                  </span>
                  <ArrowRight className="mt-1 h-4 w-4 shrink-0 text-stone-400 group-hover:text-orange-700" />
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

function RestaurantFacts({ restaurant }: { restaurant: RestaurantSummary }) {
  return (
    <span className="mt-1.5 block">
      <span className="block text-sm text-stone-600">{restaurant.cuisine}</span>
      <span className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-stone-600">
        <span className="inline-flex items-center gap-1"><Star className="h-3.5 w-3.5 fill-amber-400 text-amber-600" />{restaurant.rating.toFixed(1)}</span>
        <span>{restaurant.distance_km.toFixed(1)} km</span>
        {restaurant.is_open
          ? <span className="inline-flex items-center gap-1"><Clock3 className="h-3.5 w-3.5" />{restaurant.eta_min} min</span>
          : <span className="font-semibold text-stone-700">Closed</span>}
      </span>
    </span>
  );
}
