import { useEffect, useState } from 'react';
import { Clock3, Loader2, ReceiptText } from 'lucide-react';
import { fetchOrders } from '../api';
import type { OrderRecord, OrderStatus } from '../types';

const PAGE_SIZE = 20;
const labels: Record<OrderStatus, string> = {
  PLACED: 'Placed',
  ACCEPTED: 'Accepted',
  PREPARING: 'Preparing',
  OUT_FOR_DELIVERY: 'On the way',
  DELIVERED: 'Delivered',
  CANCELLED: 'Cancelled',
};

export function OrderHistory() {
  const [orders, setOrders] = useState<OrderRecord[]>([]);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [hasMore, setHasMore] = useState(false);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    void fetchOrders(PAGE_SIZE, offset, controller.signal).then((page) => {
      if (controller.signal.aborted) return;
      setOrders((previous) => offset === 0 ? page : [
        ...previous, ...page.filter((order) => !previous.some((entry) => entry.id === order.id)),
      ]);
      setHasMore(page.length === PAGE_SIZE);
    }).catch((reason: unknown) => {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : 'Orders could not load.');
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [offset, reload]);

  return (
    <section aria-labelledby="orders-title" className="h-full overflow-y-auto rounded-2xl border border-stone-200 bg-white">
      <header className="border-b border-orange-100 bg-orange-50 px-5 py-6 sm:px-8">
        <h2 id="orders-title" className="text-2xl font-bold tracking-tight text-stone-950 sm:text-3xl">Order history</h2>
      </header>
      <div className="mx-auto max-w-4xl space-y-4 p-5 sm:p-8">
        {error && (
          <div role="alert" className="rounded-xl bg-red-50 p-4 text-sm text-red-800">
            {error} <button onClick={() => setReload((value) => value + 1)} className="font-semibold underline">Try again</button>
          </div>
        )}
        {orders.length === 0 && !loading && !error && (
          <div className="rounded-xl border border-dashed border-stone-200 py-12 text-center">
            <ReceiptText className="mx-auto mb-3 h-6 w-6 text-orange-700" />
            <p className="font-semibold text-stone-900">No orders yet</p>
            <p className="mt-1 text-sm text-stone-600">Your placed orders will appear here.</p>
          </div>
        )}
        {orders.map((order) => (
          <article key={order.id} className="rounded-xl border border-stone-200">
            <header className="flex flex-wrap items-start justify-between gap-3 border-b border-stone-100 p-4 sm:px-5">
              <div>
                <h3 className="font-bold text-stone-950">{order.restaurant_name}</h3>
                <p className="mt-1 flex items-center gap-1.5 text-xs text-stone-600">
                  <Clock3 className="h-3.5 w-3.5" />
                  <time dateTime={order.created_at}>{new Intl.DateTimeFormat('en-IN', {
                    dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata',
                  }).format(new Date(order.created_at))} IST</time>
                </p>
              </div>
              <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${order.status === 'CANCELLED'
                ? 'bg-red-50 text-red-800' : order.status === 'DELIVERED' ? 'bg-emerald-50 text-emerald-800' : 'bg-orange-50 text-orange-800'}`}>
                {labels[order.status]}
              </span>
            </header>
            <ul className="space-y-2 p-4 text-sm sm:px-5">
              {order.items.map((item, index) => (
                <li key={`${item.dish_id}-${index}`} className="flex justify-between gap-4">
                  <span className="text-stone-700">{item.quantity} × {item.dish_name}</span>
                  <span className="shrink-0 tabular-nums text-stone-600">₹{item.line_total.toFixed(2)}</span>
                </li>
              ))}
            </ul>
            <div className="flex justify-between gap-4 border-t border-stone-100 p-4 text-sm sm:px-5">
              <span className="text-stone-600">Total including tax and delivery</span>
              <strong className="tabular-nums text-stone-950">₹{order.total.toFixed(2)}</strong>
            </div>
          </article>
        ))}
        {loading && <p role="status" className="flex items-center gap-2 py-4 text-sm text-stone-600"><Loader2 className="h-4 w-4 animate-spin" /> Loading orders…</p>}
        {hasMore && !loading && !error && (
          <button onClick={() => setOffset((value) => value + PAGE_SIZE)}
            className="rounded-xl border border-stone-200 px-4 py-2 text-sm font-semibold text-stone-800 hover:border-orange-300">
            Load older orders
          </button>
        )}
      </div>
    </section>
  );
}
