import { useEffect, useState } from 'react';
import {
  Users,
  ShieldCheck,
  ShieldAlert,
  ArrowLeft,
  Plus,
  ShoppingCart,
  Loader2,
  Share2,
  Check,
  Store,
} from 'lucide-react';
import {
  addGroupItem,
  checkoutGroupOrder,
  fetchGroupOrder,
  fetchMenu,
  fetchRestaurants,
  getToken,
  joinGroupOrder,
  removeGroupMember,
} from '../api';
import {
  COMMON_ALLERGENS,
  type CartState,
  type DietType,
  type DishItem,
  type GroupOrderView,
  type RestaurantSummary,
  type UserProfile,
} from '../types';

interface GroupOrderPageProps {
  shareCode: string;
  user: UserProfile | null;
  onBackHome: () => void;
  onSignIn: () => void;
  onCartImported: (cart: CartState) => void;
}

export function GroupOrderPage({ shareCode, user, onBackHome, onSignIn, onCartImported }: GroupOrderPageProps) {
  const [group, setGroup] = useState<GroupOrderView | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);
  const [copied, setCopied] = useState(false);

  // Join form
  const [memberName, setMemberName] = useState(user?.name ?? '');
  const [memberDiet, setMemberDiet] = useState<DietType>('veg');
  const [memberAllergens, setMemberAllergens] = useState<string[]>([]);
  const [joining, setJoining] = useState(false);
  const [memberToken, setMemberToken] = useState(() => sessionStorage.getItem(`twiggy-group-${shareCode}`) || '');

  // Browse safe items (requires auth token for catalog API)
  const [restaurants, setRestaurants] = useState<RestaurantSummary[]>([]);
  const [selectedRest, setSelectedRest] = useState<RestaurantSummary | null>(null);
  const [dishes, setDishes] = useState<DishItem[]>([]);
  const [menuLoading, setMenuLoading] = useState(false);
  const [addingId, setAddingId] = useState<string | null>(null);
  const [checkingOut, setCheckingOut] = useState(false);

  const hasAuth = !!getToken();

  async function loadGroup() {
    setLoading(true);
    setError(null);
    try {
      const view = await fetchGroupOrder(shareCode);
      setGroup(view);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Group order not found.');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadGroup();
  }, [shareCode]);

  useEffect(() => {
    if (!hasAuth) return;
    fetchRestaurants({ only_open: true, limit: 15 })
      .then((res) => {
        setRestaurants(res.restaurants);
        if (group?.restaurant_id) {
          const match = res.restaurants.find((r) => r.id === group.restaurant_id);
          if (match) void openRestaurant(match);
        }
      })
      .catch(() => {
        // ignore
      });
  }, [hasAuth, group?.restaurant_id]);

  async function openRestaurant(r: RestaurantSummary) {
    setSelectedRest(r);
    setMenuLoading(true);
    try {
      const res = await fetchMenu(r.id, { limit: 30 });
      setDishes(res.dishes);
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Could not load menu' });
    } finally {
      setMenuLoading(false);
    }
  }

  async function handleJoin(e: React.FormEvent) {
    e.preventDefault();
    if (!memberName.trim()) return;
    setJoining(true);
    setFeedback(null);
    try {
      const updated = await joinGroupOrder(shareCode, {
        name: memberName.trim(),
        diet: memberDiet,
        allergens: memberAllergens,
      });
      if (updated.member_session_token) {
        sessionStorage.setItem(`twiggy-group-${shareCode}`, updated.member_session_token);
        setMemberToken(updated.member_session_token);
      }
      setGroup((previous) => ({ ...updated, host_user_id: previous?.host_user_id ?? null }));
      setFeedback({ type: 'ok', text: `Joined as ${memberName.trim()} (${memberDiet}).` });
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Failed to join.' });
    } finally {
      setJoining(false);
    }
  }

  async function handleAddDish(dish: DishItem) {
    if (!memberToken) {
      setFeedback({ type: 'err', text: 'Join the group before adding items.' });
      return;
    }
    setAddingId(dish.id);
    setFeedback(null);
    try {
      const res = await addGroupItem(shareCode, dish.id, memberToken);
      if (res.ok && res.group) {
        setGroup((previous) => ({ ...res.group!, host_user_id: previous?.host_user_id ?? null }));
        setFeedback({ type: 'ok', text: `Added ${dish.name} to group cart.` });
      } else if (res.error) {
        setFeedback({ type: 'err', text: `${res.error.code}: ${res.error.message}` });
      }
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Failed to add item.' });
    } finally {
      setAddingId(null);
    }
  }

  async function handleCheckout() {
    setCheckingOut(true);
    setFeedback(null);
    try {
      let res = await checkoutGroupOrder(shareCode);
      if (res.error?.code === 'CART_MISMATCH' && res.error.message.includes('another restaurant')
          && window.confirm('Replace your current cart with this group order?')) {
        res = await checkoutGroupOrder(shareCode, true);
      }
      if (res.ok && res.cart) {
        onCartImported(res.cart);
        setFeedback({ type: 'ok', text: 'Imported group items into your cart! Returning home…' });
        setTimeout(() => onBackHome(), 800);
      } else if (res.error) {
        setFeedback({ type: 'err', text: `${res.error.code}: ${res.error.message}` });
      }
    } catch (err) {
      setFeedback({ type: 'err', text: err instanceof Error ? err.message : 'Checkout failed.' });
    } finally {
      setCheckingOut(false);
    }
  }

  function copyLink() {
    void navigator.clipboard?.writeText(window.location.href);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  }

  function toggleAllergen(a: string) {
    setMemberAllergens((prev) => (prev.includes(a) ? prev.filter((x) => x !== a) : [...prev, a]));
  }

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#FAFAF8] text-sm text-stone-500">
        <Loader2 className="mr-2 h-5 w-5 animate-spin text-orange-500" /> Loading group order…
      </div>
    );
  }

  if (error || !group) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center bg-[#FAFAF8] p-6 text-center">
        <ShieldAlert className="h-10 w-10 text-red-500" />
        <h1 className="mt-3 text-lg font-bold text-stone-900">Group order not found</h1>
        <p className="mt-1 text-sm text-stone-500">{error ?? `Code ${shareCode} does not exist.`}</p>
        <button
          type="button"
          onClick={onBackHome}
          className="mt-5 inline-flex items-center gap-1.5 rounded-xl bg-orange-500 px-4 py-2 text-sm font-semibold text-white hover:bg-orange-600"
        >
          <ArrowLeft className="h-4 w-4" /> Back to Twiggy
        </button>
      </div>
    );
  }

  const isHost = !!user && user.id === group.host_user_id;

  return (
    <div className="min-h-screen bg-[#FAFAF8] pb-12">
      <header className="sticky top-0 z-20 border-b border-stone-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 py-3">
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={onBackHome}
              className="inline-flex items-center gap-1 rounded-xl border border-stone-200 px-3 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-50"
            >
              <ArrowLeft className="h-3.5 w-3.5" /> Home
            </button>
            <div>
              <h1 className="flex items-center gap-2 text-sm font-bold text-stone-900 sm:text-base">
                <Users className="h-4 w-4 text-orange-500" />
                Group Order · <span className="font-mono text-orange-600">{group.share_code}</span>
              </h1>
              <p className="text-[11px] text-stone-500">
                {group.restaurant_name ?? 'Any restaurant'} · {group.members.length} member(s)
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={copyLink}
            className="inline-flex items-center gap-1.5 rounded-xl bg-stone-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-stone-800"
          >
            {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Share2 className="h-3.5 w-3.5" />}
            {copied ? 'Copied!' : 'Copy Invite Link'}
          </button>
        </div>
      </header>

      <main className="mx-auto mt-6 max-w-6xl space-y-5 px-4">
        {/* Strictest diet & union allergen safety banner */}
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-emerald-200 bg-emerald-50/70 px-5 py-3.5">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <ShieldCheck className="h-5 w-5 text-emerald-600" />
            <span className="font-bold text-emerald-900">Group Safety Guard:</span>
            <span className="rounded-full bg-white px-2.5 py-0.5 font-semibold text-emerald-800 ring-1 ring-emerald-200">
              Strictest diet: {group.strictest_diet}
            </span>
            {group.union_allergens.length > 0 ? (
              group.union_allergens.map((a) => (
                <span
                  key={a}
                  className="rounded-full bg-red-100 px-2.5 py-0.5 font-semibold text-red-700"
                >
                  no {a}
                </span>
              ))
            ) : (
              <span className="text-emerald-700">Group allergy restrictions are checked when adding items</span>
            )}
          </div>
          {isHost && group.items.length > 0 && (
            <button
              type="button"
              onClick={handleCheckout}
              disabled={checkingOut}
              className="inline-flex items-center gap-1.5 rounded-xl bg-orange-500 px-4 py-2 text-xs font-semibold text-white shadow-sm hover:bg-orange-600 disabled:opacity-50"
            >
              {checkingOut ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <ShoppingCart className="h-3.5 w-3.5" />
              )}
              Import to My Cart
            </button>
          )}
        </div>

        {feedback && (
          <div
            className={`rounded-xl px-4 py-2.5 text-xs font-medium ${
              feedback.type === 'ok'
                ? 'border border-emerald-200 bg-emerald-50 text-emerald-700'
                : 'border border-red-200 bg-red-50 text-red-700'
            }`}
          >
            {feedback.text}
          </div>
        )}

        <div className="grid grid-cols-1 gap-5 lg:grid-cols-3">
          {/* Left: Join & Members & Group Cart */}
          <div className="space-y-5">
            <form
              onSubmit={handleJoin}
              className="rounded-2xl border border-stone-200 bg-white p-4 shadow-sm"
            >
              <h2 className="text-sm font-bold text-stone-900">Join this order</h2>
              <p className="mt-0.5 text-xs text-stone-500">
                Your diet &amp; allergens are merged into the group guardrails.
              </p>
              <div className="mt-3 space-y-3">
                <input
                  value={memberName}
                  onChange={(e) => setMemberName(e.target.value)}
                  placeholder="Your name (e.g. Priya)"
                  required
                  className="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs outline-none focus:border-orange-400 focus:bg-white"
                />
                <select
                  value={memberDiet}
                  onChange={(e) => setMemberDiet(e.target.value as DietType)}
                  className="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs outline-none focus:border-orange-400 focus:bg-white"
                >
                  <option value="jain">Jain</option>
                  <option value="veg">Veg</option>
                  <option value="eggetarian">Eggetarian</option>
                  <option value="nonveg">Non-veg</option>
                </select>
                <div>
                  <span className="text-[11px] font-medium text-stone-500">Allergens:</span>
                  <div className="mt-1.5 flex flex-wrap gap-1.5">
                    {COMMON_ALLERGENS.map((a) => {
                      const active = memberAllergens.includes(a);
                      return (
                        <button
                          key={a}
                          type="button"
                          onClick={() => toggleAllergen(a)}
                          className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium transition ${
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
                <button
                  type="submit"
                  disabled={joining}
                  className="w-full rounded-xl bg-stone-900 py-2 text-xs font-semibold text-white hover:bg-stone-800 disabled:opacity-50"
                >
                  {joining ? 'Joining…' : 'Join Group'}
                </button>
              </div>
            </form>

            <div className="rounded-2xl border border-stone-200 bg-white p-4 shadow-sm">
              <h2 className="text-sm font-bold text-stone-900">Members ({group.members.length})</h2>
              <ul className="mt-2.5 space-y-2 text-xs">
                {group.members.map((m, idx) => (
                  <li
                    key={`${m.name}-${idx}`}
                    className="flex items-center justify-between rounded-xl bg-stone-50 px-3 py-2"
                  >
                    <span className="font-semibold text-stone-800">{m.name}</span>
                    {isHost && m.member_id && !m.is_host && (
                      <button type="button" className="text-red-700" onClick={() => {
                        void removeGroupMember(shareCode, m.member_id!).then(setGroup).catch((err: Error) => {
                          setFeedback({ type: 'err', text: err.message });
                        });
                      }}>Remove</button>
                    )}
                  </li>
                ))}
              </ul>
            </div>

            <div className="rounded-2xl border border-stone-200 bg-white p-4 shadow-sm">
              <h2 className="text-sm font-bold text-stone-900">
                Group Cart ({group.items.length})
              </h2>
              {group.items.length === 0 ? (
                <p className="mt-2 text-xs text-stone-400">No items added yet.</p>
              ) : (
                <>
                  <ul className="mt-2.5 space-y-1.5 text-xs">
                    {group.items.map((item) => (
                      <li key={`${item.dish_id}-${item.added_by}`} className="flex justify-between">
                        <span className="text-stone-700">
                          {item.quantity}× {item.dish_name}{' '}
                          <span className="text-stone-400">({item.added_by})</span>
                        </span>
                        <span className="tabular-nums font-semibold text-stone-900">
                          ₹{item.line_total.toFixed(0)}
                        </span>
                      </li>
                    ))}
                  </ul>
                  <div className="mt-3 flex justify-between border-t border-stone-100 pt-2 text-sm font-bold text-stone-900">
                    <span>Total</span>
                    <span className="tabular-nums">₹{group.total.toFixed(2)}</span>
                  </div>
                </>
              )}
            </div>
          </div>

          {/* Right: Browse & Add Safe Items */}
          <div className="lg:col-span-2 rounded-2xl border border-stone-200 bg-white p-4 shadow-sm">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="flex items-center gap-2 text-sm font-bold text-stone-900">
                <Store className="h-4 w-4 text-orange-500" />
                {selectedRest ? selectedRest.name : 'Pick a Restaurant'}
              </h2>
              {selectedRest && !group.restaurant_id && (
                <button
                  type="button"
                  onClick={() => setSelectedRest(null)}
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
        </div>
      </main>
    </div>
  );
}
