import { useEffect, useState } from 'react';
import { CheckCircle2, ChefHat, Clock, Bike, XCircle, PackageCheck, Loader2 } from 'lucide-react';
import { cancelOrder, streamOrder } from '../api';
import type { OrderRecord, OrderStatus, OrderStreamEvent } from '../types';

const STEPS: Array<{ status: OrderStatus; label: string; Icon: typeof Clock }> = [
  { status: 'PLACED', label: 'Placed', Icon: PackageCheck },
  { status: 'ACCEPTED', label: 'Accepted', Icon: CheckCircle2 },
  { status: 'PREPARING', label: 'Preparing', Icon: ChefHat },
  { status: 'OUT_FOR_DELIVERY', label: 'On the way', Icon: Bike },
  { status: 'DELIVERED', label: 'Delivered', Icon: CheckCircle2 },
];

interface OrderTrackerProps {
  order: OrderRecord;
  onOrderUpdated?: (order: OrderRecord) => void;
}

export function OrderTracker({ order, onOrderUpdated }: OrderTrackerProps) {
  const [status, setStatus] = useState<OrderStatus>(order.status);
  const [etaMin, setEtaMin] = useState<number>(order.eta_min);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    setStatus(order.status);
    setEtaMin(order.eta_min);
  }, [order.id, order.status, order.eta_min]);

  useEffect(() => {
    if (order.status === 'DELIVERED' || order.status === 'CANCELLED') {
      setConnected(false);
      return;
    }
    const aborter = new AbortController();
    let retry: ReturnType<typeof setTimeout> | undefined;
    const connect = async () => {
      try {
        await streamOrder(order.id, (event, payload) => {
        if (event !== 'order_status' || !payload || typeof payload !== 'object') return;
        const data = payload as OrderStreamEvent;
        if (data.status) setStatus(data.status);
        if (typeof data.eta_min === 'number') setEtaMin(data.eta_min);
        if (data.status === 'DELIVERED' || data.status === 'CANCELLED') {
          aborter.abort();
          setConnected(false);
        }
        }, () => setConnected(true), aborter.signal);
      } catch {
        // Retry a dropped tracking connection while this card is mounted.
      } finally {
        if (!aborter.signal.aborted) {
          setConnected(false);
          retry = setTimeout(() => void connect(), 2500);
        }
      }
    };
    void connect();

    return () => {
      aborter.abort();
      if (retry !== undefined) clearTimeout(retry);
    };
  }, [order.id]);

  const canCancel = status === 'PLACED' || status === 'ACCEPTED';
  const currentIdx = STEPS.findIndex((s) => s.status === status);

  async function handleCancel() {
    setCancelling(true);
    setError(null);
    try {
      const res = await cancelOrder(order.id);
      if (res.ok && res.order) {
        setStatus(res.order.status);
        onOrderUpdated?.(res.order);
      } else {
        setError(res.error?.message ?? 'Could not cancel order.');
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Cancel failed.');
    } finally {
      setCancelling(false);
    }
  }

  return (
    <div className="mt-2 rounded-2xl border border-stone-200 bg-white p-4 shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            <span className="text-sm font-semibold text-stone-900">{order.restaurant_name}</span>
            <span
              className={`rounded-full px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide ${
                status === 'CANCELLED'
                  ? 'bg-red-100 text-red-700'
                  : status === 'DELIVERED'
                    ? 'bg-emerald-100 text-emerald-700'
                    : 'bg-orange-100 text-orange-700'
              }`}
            >
              {status.replace(/_/g, ' ')}
            </span>
          </div>
          <p className="mt-0.5 text-xs text-stone-500">
            Order #{order.id.slice(0, 8)} · ₹{order.total.toFixed(0)} · ETA ~{etaMin} min
            {connected && (
              <span className="ml-2 inline-flex items-center gap-1 text-emerald-600">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" /> live
              </span>
            )}
          </p>
        </div>

        {canCancel && (
          <button
            type="button"
            onClick={handleCancel}
            disabled={cancelling}
            className="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-red-50 px-2.5 py-1 text-xs font-medium text-red-700 transition hover:bg-red-100 disabled:opacity-50"
          >
            {cancelling ? <Loader2 className="h-3 w-3 animate-spin" /> : <XCircle className="h-3 w-3" />}
            Cancel
          </button>
        )}
      </div>

      {status === 'CANCELLED' ? (
        <div className="mt-3 flex items-center gap-2 rounded-xl bg-red-50 px-3 py-2 text-xs font-medium text-red-700">
          <XCircle className="h-4 w-4 shrink-0" />
          Order cancelled.
        </div>
      ) : (
        <div className="mt-4 grid grid-cols-5 gap-1">
          {STEPS.map((step, i) => {
            const done = currentIdx >= i;
            const active = currentIdx === i && status !== 'DELIVERED';
            const Icon = step.Icon;
            return (
              <div key={step.status} className="flex flex-col items-center text-center">
                <div className="relative flex w-full items-center justify-center">
                  {i > 0 && (
                    <div
                      className={`absolute left-0 right-1/2 top-1/2 h-0.5 -translate-y-1/2 ${
                        done ? 'bg-emerald-500' : 'bg-stone-200'
                      }`}
                    />
                  )}
                  {i < STEPS.length - 1 && (
                    <div
                      className={`absolute left-1/2 right-0 top-1/2 h-0.5 -translate-y-1/2 ${
                        currentIdx > i ? 'bg-emerald-500' : 'bg-stone-200'
                      }`}
                    />
                  )}
                  <div
                    className={`relative z-10 flex h-7 w-7 items-center justify-center rounded-full border-2 transition ${
                      done
                        ? active
                          ? 'border-orange-500 bg-orange-500 text-white shadow-sm'
                          : 'border-emerald-500 bg-emerald-500 text-white'
                        : 'border-stone-200 bg-white text-stone-400'
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5" />
                  </div>
                </div>
                <span
                  className={`mt-1.5 text-[10px] leading-tight ${
                    done ? 'font-semibold text-stone-800' : 'text-stone-400'
                  }`}
                >
                  {step.label}
                </span>
              </div>
            );
          })}
        </div>
      )}

      {error && <p className="mt-2 text-xs text-red-600">{error}</p>}
    </div>
  );
}
