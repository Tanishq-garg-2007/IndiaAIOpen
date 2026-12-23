import { AlertTriangle, CheckCircle2, ShieldCheck } from 'lucide-react';
import type { PreviewOrderOutput } from '../types';

export function OrderPreviewCard({
  preview,
  readyToReconfirm,
  disabled,
  onConfirm,
}: {
  preview: PreviewOrderOutput;
  readyToReconfirm: boolean;
  disabled: boolean;
  onConfirm: () => void;
}) {
  const cart = preview.cart!;
  const needsHv = preview.high_value_reconfirm_required;

  return (
    <div className="rounded-2xl border border-orange-200 bg-orange-50/40 p-4 shadow-sm">
      <div className="flex items-start justify-between gap-2">
        <div>
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-bold text-emerald-700">
            <ShieldCheck className="h-3 w-3" /> PRE-VERIFIED ORDER PREVIEW
          </span>
          <h4 className="mt-1.5 text-sm font-bold text-stone-900">
            {cart.restaurant_name || 'Your Order'}
          </h4>
        </div>
        <div className="text-right">
          <div className="tabular-nums text-base font-extrabold text-stone-900">
            ₹{cart.total.toFixed(2)}
          </div>
          <div className="text-[11px] text-stone-500">ETA ~{cart.eta_min} min</div>
        </div>
      </div>

      <ul className="mt-3 divide-y divide-orange-200/50 rounded-xl bg-white px-3 py-1 text-xs ring-1 ring-orange-100">
        {cart.items.map((item) => (
          <li key={item.dish_id} className="flex justify-between py-1.5">
            <span className="text-stone-700">
              {item.quantity}× {item.dish_name}
            </span>
            <span className="tabular-nums font-medium text-stone-900">
              ₹{item.line_total.toFixed(0)}
            </span>
          </li>
        ))}
      </ul>

      {preview.delivery_address && (
        <p className="mt-2 text-xs text-stone-600">Deliver to {preview.delivery_address}</p>
      )}

      {preview.warnings && preview.warnings.length > 0 && (
        <div className="mt-2.5 space-y-1">
          {preview.warnings.map((w, i) => (
            <div
              key={i}
              className="flex items-start gap-1.5 rounded-lg bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800 ring-1 ring-amber-200/70"
            >
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>{w}</span>
            </div>
          ))}
        </div>
      )}

      <div className="mt-3 flex items-center justify-between gap-2">
        <span className="font-mono text-[10px] text-stone-400">
          id: {preview.confirmation_id?.slice(0, 10)}
        </span>
        <button
          type="button"
          onClick={onConfirm}
          disabled={disabled}
          className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-4 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-emerald-700 disabled:cursor-not-allowed disabled:opacity-40"
        >
          <CheckCircle2 className="h-3.5 w-3.5" />
          {needsHv ? (readyToReconfirm ? 'Confirm Again & Place Order' : 'Confirm Order') : 'Confirm & Place Order'}
        </button>
      </div>
    </div>
  );
}
