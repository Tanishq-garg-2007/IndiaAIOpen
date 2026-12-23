import { useEffect, useRef, useState } from 'react';
import { Loader2, X } from 'lucide-react';
import { placeOrder } from '../api';
import type { PreviewOrderOutput } from '../types';

export function ManualCheckout({ preview, onClose, onPlaced }: {
  preview: PreviewOrderOutput;
  onClose: () => void;
  onPlaced: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [challenge, setChallenge] = useState<string | null>(null);
  const [placing, setPlacing] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  const cart = preview.cart;
  if (!cart || !preview.confirmation_id) return null;
  const confirmationId = preview.confirmation_id;

  async function confirm() {
    if (placing) return;
    setPlacing(true);
    setError('');
    try {
      const result = await placeOrder(confirmationId, Boolean(challenge), challenge ?? undefined);
      if (result.ok && result.order) {
        onPlaced();
      } else {
        const id = result.error?.details?.reconfirmation_id;
        if (result.error?.code === 'HIGH_VALUE_RECONFIRM_REQUIRED' && typeof id === 'string') {
          setChallenge(id);
        } else {
          setError(result.error?.message ?? 'The order could not be placed.');
        }
      }
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'The order could not be placed.');
    } finally {
      setPlacing(false);
    }
  }

  return (
    <dialog ref={dialog} aria-labelledby="manual-checkout-title"
      onCancel={(event) => { event.preventDefault(); if (!placing) onClose(); }}
      className="m-auto max-h-[90dvh] w-[calc(100%-2rem)] max-w-md overflow-y-auto rounded-2xl border border-stone-200 bg-white p-5 text-stone-900 shadow-xl backdrop:bg-stone-900/40 sm:p-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 id="manual-checkout-title" className="text-xl font-bold">Review your order</h2>
          <p className="mt-1 text-sm text-stone-600">{cart.restaurant_name}</p>
        </div>
        <button aria-label="Close checkout" onClick={onClose} disabled={placing} className="rounded-lg p-1.5 text-stone-600 hover:bg-stone-100">
          <X className="h-5 w-5" />
        </button>
      </div>
      <ul className="my-4 space-y-2 border-y border-stone-100 py-4 text-sm">
        {cart.items.map((item) => (
          <li key={item.dish_id} className="flex justify-between gap-4">
            <span>{item.quantity} × {item.dish_name}</span><span className="shrink-0">₹{item.line_total.toFixed(2)}</span>
          </li>
        ))}
      </ul>
      <p className="flex justify-between gap-4 text-sm"><span>Total including tax and delivery</span><strong>₹{cart.total.toFixed(2)}</strong></p>
      {preview.delivery_address && <p className="mt-2 text-sm text-stone-600">Deliver to {preview.delivery_address}</p>}
      {cart.eta_min > 0 && <p className="mt-1 text-sm text-stone-600">Estimated delivery in {cart.eta_min} min</p>}
      {preview.warnings.length > 0 && (
        <ul className="mt-4 space-y-1 rounded-xl bg-amber-50 p-3 text-sm text-amber-900">
          {preview.warnings.map((warning) => <li key={warning}>{warning}</li>)}
        </ul>
      )}
      {challenge && <p role="status" className="mt-4 text-sm font-semibold text-amber-900">Please confirm the total of ₹{cart.total.toFixed(2)} again.</p>}
      {error && <p role="alert" className="mt-4 rounded-xl bg-red-50 p-3 text-sm text-red-800">{error}</p>}
      <button type="button" onClick={() => void confirm()} disabled={placing}
        className="mt-5 flex w-full items-center justify-center gap-2 rounded-xl bg-orange-700 px-4 py-2.5 text-sm font-semibold text-white hover:bg-orange-800 disabled:opacity-50">
        {placing && <Loader2 className="h-4 w-4 animate-spin" />}
        {challenge ? 'Confirm high-value order' : preview.high_value_reconfirm_required ? 'Continue to confirmation' : 'Place order'}
      </button>
    </dialog>
  );
}
