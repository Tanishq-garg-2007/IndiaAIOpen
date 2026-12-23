import { useState } from 'react';
import {
  ShoppingBag,
  Minus,
  Plus,
  Trash2,
  Clock,
  ShieldAlert,
  ShieldCheck,
  Store,
  Loader2,
  ArrowRight,
} from 'lucide-react';
import {
  clearCart,
  removeCartItem,
  updateCartItemQty,
} from '../api';
import type {
  CartState,
  UserProfile,
} from '../types';

interface CartSidebarProps {
  user: UserProfile;
  cart: CartState | null;
  onCartChange: (cart: CartState) => void;
  onPreviewOrder: () => Promise<void>;
  previewing: boolean;
  onBrowseMenu?: () => void;
}

export function CartSidebar({
  user,
  cart,
  onCartChange,
  onPreviewOrder,
  previewing,
  onBrowseMenu,
}: CartSidebarProps) {
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const items = cart?.items ?? [];
  const total = cart?.total ?? 0;
  const budget = user.budget || 500;
  const pct = Math.min(100, Math.round((total / budget) * 100));
  const overBudget = total > budget;

  async function handleQty(dishId: string, nextQty: number) {
    setBusyId(dishId);
    setError(null);
    try {
      if (nextQty <= 0) {
        const res = await removeCartItem(dishId);
        onCartChange(res.cart);
      } else {
        const res = await updateCartItemQty(dishId, nextQty);
        if (res.ok && res.cart) {
          onCartChange(res.cart);
        } else if (res.error) {
          setError(`${res.error.code}: ${res.error.message}`);
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update cart.');
    } finally {
      setBusyId(null);
    }
  }

  async function handleClear() {
    setBusyId('__clear__');
    setError(null);
    try {
      const res = await clearCart();
      onCartChange(res.cart);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to clear cart.');
    } finally {
      setBusyId(null);
    }
  }

  return (
      <aside className="flex h-full flex-col rounded-2xl border border-stone-200 bg-white shadow-sm">
        <div className="flex items-center justify-between border-b border-stone-100 px-4 py-3.5">
          <div className="flex items-center gap-2">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-orange-50 text-orange-600">
              <ShoppingBag className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-bold text-stone-900">Your Cart</h2>
              {cart?.restaurant_name ? (
                <p className="truncate text-[11px] text-stone-500">{cart.restaurant_name}</p>
              ) : (
                <p className="text-[11px] text-stone-400">Empty basket</p>
              )}
            </div>
          </div>

          {onBrowseMenu && <button
            type="button"
            onClick={onBrowseMenu}
            className="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1.5 text-xs font-medium text-stone-700 transition hover:border-orange-300 hover:bg-orange-50 hover:text-orange-700"
          >
            <Store className="h-3.5 w-3.5" /> Browse
          </button>}
        </div>

        {/* Budget Meter */}
        <div className="border-b border-stone-100 px-4 py-3">
          <div className="flex items-center justify-between text-[11px]">
            <span className="font-medium text-stone-600">Budget meter</span>
            <span className={`tabular-nums font-semibold ${overBudget ? 'text-red-600' : 'text-stone-800'}`}>
              ₹{total.toFixed(0)} / ₹{budget.toFixed(0)}
            </span>
          </div>
          <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-stone-100">
            <div
              className={`h-full rounded-full transition-all duration-300 ${
                overBudget ? 'bg-red-500' : pct > 80 ? 'bg-amber-500' : 'bg-emerald-500'
              }`}
              style={{ width: `${pct}%` }}
            />
          </div>
          {cart?.budget_warning && (
            <p className="mt-1.5 flex items-start gap-1 text-[11px] text-amber-700">
              <ShieldAlert className="mt-0.5 h-3 w-3 shrink-0" />
              <span>{cart.budget_warning}</span>
            </p>
          )}
          {cart?.high_value_required && (
            <p className="mt-1.5 flex items-start gap-1 rounded-lg bg-red-50 px-2 py-1 text-[11px] font-medium text-red-700">
              <ShieldAlert className="mt-0.5 h-3 w-3 shrink-0" />
              <span>Over ₹2,000 — second confirmation required at checkout.</span>
            </p>
          )}
        </div>

        {/* Allergen Safety Chips */}
        {user.allergens.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 border-b border-stone-100 px-4 py-2.5">
            <span className="inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide text-emerald-700">
              <ShieldCheck className="h-3 w-3" /> Guarded:
            </span>
            {user.allergens.map((a) => (
              <span
                key={a}
                className="rounded-full bg-red-50 px-2 py-0.5 text-[10px] font-semibold text-red-700 ring-1 ring-red-200/70"
              >
                no {a}
              </span>
            ))}
          </div>
        )}

        {/* Items */}
        <div className="scrollbar-thin flex-1 overflow-y-auto px-4 py-3">
          {items.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center py-10 text-center">
              <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-stone-100 text-stone-400">
                <ShoppingBag className="h-5 w-5" />
              </div>
              <p className="mt-3 text-sm font-medium text-stone-700">Nothing in your cart yet</p>
              <p className="mt-1 max-w-[200px] text-xs text-stone-400">
                Ask Genie to find safe dishes or browse restaurants directly.
              </p>
              {onBrowseMenu && <button
                type="button"
                onClick={onBrowseMenu}
                className="mt-4 rounded-xl bg-orange-500 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-orange-600"
              >
                Explore Menus
              </button>}
            </div>
          ) : (
            <ul className="space-y-2.5">
              {items.map((item) => (
                <li
                  key={item.dish_id}
                  className="rounded-xl border border-stone-100 bg-stone-50/60 p-2.5"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-1.5">
                        <span
                          className={`inline-flex h-3 w-3 shrink-0 items-center justify-center rounded-[2px] border ${
                            item.is_veg ? 'border-emerald-600' : 'border-red-600'
                          }`}
                        >
                          <span
                            className={`h-1.5 w-1.5 rounded-full ${
                              item.is_veg ? 'bg-emerald-600' : 'bg-red-600'
                            }`}
                          />
                        </span>
                        <span className="truncate text-xs font-semibold text-stone-900">
                          {item.dish_name}
                        </span>
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-1 text-[10px] text-stone-500">
                        <span className="tabular-nums">₹{item.unit_price.toFixed(0)}</span>
                        {item.jain_friendly && (
                          <span className="rounded bg-emerald-100 px-1 py-0.5 font-medium text-emerald-700">
                            Jain
                          </span>
                        )}
                        {item.added_by && item.added_by !== 'host' && (
                          <span className="rounded bg-stone-200/70 px-1 py-0.5 text-stone-600">
                            by {item.added_by}
                          </span>
                        )}
                      </div>
                    </div>

                    <div className="flex flex-col items-end gap-1">
                      <span className="tabular-nums text-xs font-bold text-stone-900">
                        ₹{item.line_total.toFixed(0)}
                      </span>
                      <div className="flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-1 py-0.5">
                        <button
                          type="button"
                          disabled={busyId === item.dish_id}
                          onClick={() => handleQty(item.dish_id, item.quantity - 1)}
                          className="p-0.5 text-stone-500 hover:text-stone-900 disabled:opacity-40"
                          title="Decrease"
                        >
                          {item.quantity === 1 ? (
                            <Trash2 className="h-3 w-3 text-red-500" />
                          ) : (
                            <Minus className="h-3 w-3" />
                          )}
                        </button>
                        <span className="w-5 text-center tabular-nums text-[11px] font-semibold">
                          {item.quantity}
                        </span>
                        <button
                          type="button"
                          disabled={busyId === item.dish_id}
                          onClick={() => handleQty(item.dish_id, item.quantity + 1)}
                          className="p-0.5 text-stone-500 hover:text-stone-900 disabled:opacity-40"
                          title="Increase"
                        >
                          <Plus className="h-3 w-3" />
                        </button>
                      </div>
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          )}

          {error && (
            <div className="mt-3 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
              {error}
            </div>
          )}
        </div>

        {/* Totals & Checkout */}
        {items.length > 0 && (
          <div className="border-t border-stone-200 bg-stone-50/70 p-4">
            <div className="space-y-1 text-xs text-stone-600">
              <div className="flex justify-between">
                <span>Subtotal</span>
                <span className="tabular-nums font-medium text-stone-800">₹{cart!.subtotal.toFixed(0)}</span>
              </div>
              <div className="flex justify-between">
                <span>Delivery fee</span>
                <span className="tabular-nums">₹{cart!.delivery_fee.toFixed(0)}</span>
              </div>
              <div className="flex justify-between">
                <span>Taxes (5%)</span>
                <span className="tabular-nums">₹{cart!.taxes.toFixed(2)}</span>
              </div>
              <div className="flex justify-between border-t border-stone-200 pt-1.5 text-sm font-bold text-stone-900">
                <span>Total</span>
                <span className="tabular-nums">₹{cart!.total.toFixed(2)}</span>
              </div>
            </div>

            {cart!.eta_min > 0 && (
              <div className="mt-2 flex items-center gap-1.5 text-[11px] text-stone-500">
                <Clock className="h-3.5 w-3.5 text-orange-500" />
                <span>Estimated delivery in ~{cart!.eta_min} min</span>
              </div>
            )}

            <div className="mt-3 flex gap-2">
              <button
                type="button"
                onClick={handleClear}
                disabled={busyId === '__clear__'}
                className="rounded-xl border border-stone-200 bg-white px-3 py-2.5 text-xs font-medium text-stone-600 transition hover:bg-stone-100 disabled:opacity-50"
                title="Clear cart"
              >
                <Trash2 className="h-4 w-4" />
              </button>
              <button
                type="button"
                onClick={onPreviewOrder}
                disabled={previewing}
                className="flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-orange-500 px-4 py-2.5 text-xs font-semibold text-white shadow-sm transition hover:bg-orange-600 disabled:opacity-50"
              >
                {previewing ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <>
                    Preview Order <ArrowRight className="h-3.5 w-3.5" />
                  </>
                )}
              </button>
            </div>
          </div>
        )}
      </aside>
  );
}
