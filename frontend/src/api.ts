import type {
  AddGroupItemResponse,
  AddToCartOutput,
  AuthResponse,
  BenchmarksResponse,
  CancelOrderOutput,
  ContextSuggestionsResponse,
  DietType,
  EvalTokenRequest,
  EvalTokenResponse,
  GetMenuOutput,
  GroupMember,
  GroupOrderView,
  OrderRecord,
  PlaceOrderOutput,
  PreviewOrderOutput,
  ProfileUpdateRequest,
  SearchRestaurantsOutput,
  SignupRequest,
  TelemetrySummary,
  UserProfile,
  ViewCartOutput,
  VoiceTurnResponse,
} from './types';

const TOKEN_KEY = 'twiggy_token';
const API_BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '');

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) {
      localStorage.setItem(TOKEN_KEY, token);
    } else {
      localStorage.removeItem(TOKEN_KEY);
    }
  } catch {
    // ignore storage errors
  }
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init: RequestInit = {}, auth = true): Promise<T> {
  const headers = new Headers(init.headers);
  if (auth) {
    const token = getToken();
    if (token) headers.set('Authorization', `Bearer ${token}`);
  }
  if (init.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const res = await fetch(`${API_BASE}${path}`, { ...init, headers });
  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const data = await res.json();
      if (typeof data?.detail === 'string') {
        message = data.detail;
      } else if (typeof data?.message === 'string') {
        message = data.message;
      } else if (data?.error?.message) {
        message = String(data.error.message);
      }
    } catch {
      const text = await res.text().catch(() => '');
      if (text) message = text.slice(0, 240);
    }
    throw new ApiError(res.status, message);
  }
  return res.status === 204 ? (undefined as T) : (await res.json()) as T;
}

// ---------------------------------------------------------------------------
// Auth & Profile
// ---------------------------------------------------------------------------

export const signup = (body: SignupRequest) =>
  request<AuthResponse>('/api/auth/signup', { method: 'POST', body: JSON.stringify(body) }, false);

export const login = (email: string, password: string) =>
  request<AuthResponse>('/api/auth/login', { method: 'POST', body: JSON.stringify({ email, password }) }, false);

export const getMe = () => request<UserProfile>('/api/auth/me');

export const updateProfile = (body: ProfileUpdateRequest) =>
  request<UserProfile>('/api/auth/profile', { method: 'PUT', body: JSON.stringify(body) });

export const createEvalToken = (body: EvalTokenRequest) =>
  request<EvalTokenResponse>('/api/eval/token', { method: 'POST', body: JSON.stringify(body) }, false);

// ---------------------------------------------------------------------------
// Catalog & Cart
// ---------------------------------------------------------------------------

export function fetchRestaurants(params: {
  query?: string;
  city?: string;
  diet?: DietType;
  only_open?: boolean;
  limit?: number;
  signal?: AbortSignal;
} = {}) {
  const qs = new URLSearchParams();
  if (params.query) qs.set('query', params.query);
  if (params.city) qs.set('city', params.city);
  if (params.diet) qs.set('diet', params.diet);
  if (params.only_open !== undefined) qs.set('only_open', String(params.only_open));
  qs.set('limit', String(params.limit ?? 20));
  return request<SearchRestaurantsOutput>(`/api/restaurants?${qs.toString()}`, { signal: params.signal });
}

export function fetchMenu(restaurantId: string, params: { diet?: DietType; query?: string; limit?: number; signal?: AbortSignal } = {}) {
  const qs = new URLSearchParams();
  if (params.diet) qs.set('diet', params.diet);
  if (params.query) qs.set('query', params.query);
  qs.set('limit', String(params.limit ?? 30));
  return request<GetMenuOutput>(`/api/restaurants/${encodeURIComponent(restaurantId)}/menu?${qs.toString()}`, { signal: params.signal });
}

export const fetchCart = () => request<ViewCartOutput>('/api/cart');

export const addCartItem = (dish_id: string, quantity = 1, replace_existing = false) =>
  request<AddToCartOutput>('/api/cart/items', {
    method: 'POST',
    body: JSON.stringify({ dish_id, quantity, replace_existing }),
  });

export const updateCartItemQty = (dish_id: string, quantity: number) =>
  request<AddToCartOutput>(`/api/cart/items/${encodeURIComponent(dish_id)}`, {
    method: 'PATCH',
    body: JSON.stringify({ quantity }),
  });

export const removeCartItem = (dish_id: string) =>
  request<ViewCartOutput>(`/api/cart/items/${encodeURIComponent(dish_id)}`, { method: 'DELETE' });

export const clearCart = () => request<ViewCartOutput>('/api/cart', { method: 'DELETE' });

// ---------------------------------------------------------------------------
// Orders & SSE
// ---------------------------------------------------------------------------

export const previewOrder = (address?: string) =>
  request<PreviewOrderOutput>('/api/orders/preview', {
    method: 'POST',
    body: JSON.stringify(address ? { address } : {}),
  });

export const logout = () => request<void>('/api/auth/logout', { method: 'POST' });

export const placeOrder = (confirmation_id: string, high_value_confirmed = false, reconfirmation_id?: string) =>
  request<PlaceOrderOutput>('/api/orders/place', {
    method: 'POST',
    body: JSON.stringify({ confirmation_id, high_value_confirmed, reconfirmation_id }),
  });

export const fetchOrders = (limit = 20, offset = 0, signal?: AbortSignal) =>
  request<OrderRecord[]>(`/api/orders?limit=${limit}&offset=${offset}`, { signal });

export const cancelOrder = (order_id: string, reason = 'User requested cancellation') =>
  request<CancelOrderOutput>(`/api/orders/${encodeURIComponent(order_id)}/cancel`, {
    method: 'POST',
    body: JSON.stringify({ reason }),
  });

export async function streamOrder(
  orderId: string, onEvent: (event: string, data: unknown) => void, onOpen: () => void, signal: AbortSignal,
) {
  const token = getToken();
  const headers = new Headers({ Accept: 'text/event-stream' });
  if (token) headers.set('Authorization', `Bearer ${token}`);
  const response = await fetch(`${API_BASE}/api/orders/${encodeURIComponent(orderId)}/stream`, { headers, signal });
  if (!response.ok) throw new ApiError(response.status, 'Order tracking is unavailable');
  onOpen();
  await consumeEventStream(response, onEvent);
}

// ---------------------------------------------------------------------------
// Group Orders
// ---------------------------------------------------------------------------

export const createGroupOrder = (restaurant_id?: string) =>
  request<GroupOrderView>('/api/group', {
    method: 'POST',
    body: JSON.stringify(restaurant_id ? { restaurant_id } : {}),
  });

export const fetchGroupOrder = (code: string) =>
  request<GroupOrderView>(`/api/group/${encodeURIComponent(code)}`);

export const joinGroupOrder = (code: string, member: GroupMember) =>
  request<GroupOrderView>(
    `/api/group/${encodeURIComponent(code)}/join`,
    { method: 'POST', body: JSON.stringify(member) },
    false,
  );

export const addGroupItem = (code: string, dish_id: string, memberToken: string, quantity = 1) =>
  request<AddGroupItemResponse>(
    `/api/group/${encodeURIComponent(code)}/items`,
    { method: 'POST', headers: { 'X-Twiggy-Group-Session': memberToken }, body: JSON.stringify({ dish_id, quantity }) },
    false,
  );

export const checkoutGroupOrder = (code: string, replaceExisting = false) =>
  request<AddToCartOutput>(`/api/group/${encodeURIComponent(code)}/checkout`,
    { method: 'POST', body: JSON.stringify({ replace_existing: replaceExisting }) });

export const removeGroupMember = (code: string, memberId: string) =>
  request<GroupOrderView>(`/api/group/${encodeURIComponent(code)}/members/${encodeURIComponent(memberId)}`,
    { method: 'DELETE' });

// ---------------------------------------------------------------------------
// Context, Telemetry & Benchmarks
// ---------------------------------------------------------------------------

export const fetchContextSuggestions = (limit = 6) =>
  request<ContextSuggestionsResponse>(`/api/context/suggestions?limit=${limit}`);

export const fetchTelemetrySummary = () => request<TelemetrySummary>('/api/telemetry/summary');

export const fetchBenchmarks = () => request<BenchmarksResponse>('/api/benchmarks', {}, false);

// ---------------------------------------------------------------------------
// Voice Turn
// ---------------------------------------------------------------------------

export function sendVoiceTurn(params: {
  audioBlob: Blob;
  filename?: string;
  languageCode?: string;
  conversationId?: string | null;
  history?: Array<{ role: string; content: string }>;
}) {
  const fd = new FormData();
  fd.append('file', params.audioBlob, params.filename ?? 'voice.webm');
  fd.append('language_code', params.languageCode ?? 'hi-IN');
  if (params.conversationId) fd.append('conversation_id', params.conversationId);
  if (params.history && params.history.length > 0) {
    fd.append('history', JSON.stringify(params.history.slice(-10)));
  }
  return request<VoiceTurnResponse>('/api/voice/turn', { method: 'POST', body: fd });
}

// ---------------------------------------------------------------------------
// Genie Chat SSE Stream
// ---------------------------------------------------------------------------

export interface ChatStreamPayload {
  message: string;
  conversation_id?: string | null;
  history?: Array<{ role: string; content: string }>;
  voice_mode?: boolean;
  preferred_provider?: string | null;
  confirmation_id?: string | null;
  high_value_confirmed?: boolean;
}

export async function streamChat(
  payload: ChatStreamPayload,
  onEvent: (event: string, data: unknown) => void,
  signal?: AbortSignal,
): Promise<void> {
  const headers = new Headers({ 'Content-Type': 'application/json' });
  const token = getToken();
  if (token) headers.set('Authorization', `Bearer ${token}`);

  const res = await fetch(`${API_BASE}/api/chat/stream`, {
    method: 'POST',
    headers,
    body: JSON.stringify(payload),
    signal,
  });

  if (!res.ok) {
    let msg = `Chat stream failed (${res.status})`;
    try {
      const errData = await res.json();
      msg = errData?.detail || errData?.message || msg;
    } catch {
      // ignore
    }
    throw new ApiError(res.status, msg);
  }

  await consumeEventStream(res, onEvent);
}

async function consumeEventStream(res: Response, onEvent: (event: string, data: unknown) => void) {
  if (!res.body) throw new ApiError(500, 'Empty stream response');
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const blocks = buffer.split(/\r?\n\r?\n/);
    buffer = blocks.pop() ?? '';

    for (const block of blocks) {
      if (!block.trim()) continue;
      let eventName = 'message';
      const dataLines: string[] = [];
      for (const rawLine of block.split(/\r?\n/)) {
        if (rawLine.startsWith(':')) continue;
        if (rawLine.startsWith('event:')) {
          eventName = rawLine.slice(6).trim();
        } else if (rawLine.startsWith('data:')) {
          dataLines.push(rawLine.slice(5).trim());
        }
      }
      if (dataLines.length === 0) continue;
      const rawData = dataLines.join('\n');
      let data: unknown = rawData;
      try {
        data = JSON.parse(rawData);
      } catch {
        // Some SSE servers send plain text events.
      }
      onEvent(eventName, data);
    }
  }
}
