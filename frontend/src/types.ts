export type DietType = 'veg' | 'jain' | 'eggetarian' | 'nonveg';

export type OrderStatus =
  | 'PLACED'
  | 'ACCEPTED'
  | 'PREPARING'
  | 'OUT_FOR_DELIVERY'
  | 'DELIVERED'
  | 'CANCELLED';

export const CITIES = ['Bengaluru', 'Mumbai', 'Delhi', 'Hyderabad', 'Chennai', 'Pune'] as const;
export const COMMON_ALLERGENS = [
  'peanut',
  'dairy',
  'tree_nut',
  'gluten',
  'soy',
  'shellfish',
  'egg',
  'sesame',
  'mustard',
] as const;

export interface UserProfile {
  id: string;
  email: string;
  name: string;
  city: string;
  address: string;
  lat: number;
  lng: number;
  diet: DietType;
  allergens: string[];
  budget: number;
}

export interface AuthResponse {
  token: string;
  user: UserProfile;
}

export interface EvalTokenRequest {
  diet: DietType;
  allergens: string[];
  city: string;
  budget: number;
}

export interface EvalTokenResponse {
  token: string;
  user_id?: string | null;
}

export interface SignupRequest {
  email: string;
  password: string;
  name: string;
  city: string;
  address?: string;
  diet: DietType;
  allergens: string[];
  budget: number;
}

export interface ProfileUpdateRequest {
  name?: string;
  city?: string;
  address?: string;
  diet?: DietType;
  allergens?: string[];
  budget?: number;
}

export interface GuardrailError {
  code:
    | 'ALLERGEN_BLOCK'
    | 'DIET_BLOCK'
    | 'CLOSED_RESTAURANT'
    | 'BUDGET_WARNING'
    | 'ETA_LIMIT_EXCEEDED'
    | 'HIGH_VALUE_RECONFIRM_REQUIRED'
    | 'INVALID_CONFIRMATION'
    | 'EXPIRED_CONFIRMATION'
    | 'CART_MISMATCH'
    | 'UNAUTHORIZED_USER'
    | 'EMPTY_CART'
    | 'NOT_FOUND'
    | 'CANNOT_CANCEL';
  message: string;
  details?: Record<string, unknown>;
}

export interface TurnTelemetry {
  provider: string;
  model_id: string;
  fallback_used: boolean;
  prompt_tokens: number;
  completion_tokens: number;
  estimated_cost_usd: number;
  estimated_cost_inr: number;
  stt_ms: number;
  llm_ttft_ms: number;
  mcp_tool_ms: number;
  tts_ms: number;
  total_turn_ms: number;
  tool_calls_count: number;
  guardrail_blocks_count: number;
}

export interface RestaurantSummary {
  id: string;
  name: string;
  city: string;
  cuisine: string;
  rating: number;
  prep_time_min: number;
  eta_min: number;
  distance_km: number;
  is_open: boolean;
  avg_price: number;
  lat: number;
  lng: number;
  description_untrusted?: string;
  injection_sanitized?: boolean;
}

export interface DishItem {
  id: string;
  restaurant_id: string;
  restaurant_name: string;
  name: string;
  category: string;
  price: number;
  is_veg: boolean;
  jain_friendly: boolean;
  contains_egg: boolean;
  spice_level: number;
  allergens: string[];
  prep_time_min: number;
  rating: number;
  in_stock: boolean;
  description_untrusted?: string;
  injection_sanitized?: boolean;
}

export interface CartLine {
  dish_id: string;
  dish_name: string;
  restaurant_id: string;
  restaurant_name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
  is_veg: boolean;
  jain_friendly: boolean;
  spice_level: number;
  allergens: string[];
  added_by: string;
}

export interface CartState {
  user_id: string;
  restaurant_id: string | null;
  restaurant_name: string | null;
  items: CartLine[];
  subtotal: number;
  delivery_fee: number;
  taxes: number;
  total: number;
  eta_min: number;
  cart_hash: string;
  budget_warning: string | null;
  high_value_required: boolean;
  union_allergens: string[];
}

export interface OrderRecord {
  id: string;
  user_id: string;
  restaurant_id: string;
  restaurant_name: string;
  status: OrderStatus;
  items: CartLine[];
  subtotal: number;
  delivery_fee: number;
  taxes: number;
  total: number;
  eta_min: number;
  delivery_address: string;
  created_at: string;
  updated_at: string;
  status_history: Array<Record<string, unknown>>;
}

export interface SearchRestaurantsOutput {
  restaurants: RestaurantSummary[];
  total_found: number;
  applied_filters: Record<string, unknown>;
}

export interface GetMenuOutput {
  restaurant: RestaurantSummary;
  dishes: DishItem[];
  total_dishes: number;
  blocked_note: string | null;
}

export interface AddToCartOutput {
  ok: boolean;
  cart: CartState | null;
  error: GuardrailError | null;
  warning: string | null;
}

export interface ViewCartOutput {
  cart: CartState;
}

export interface PreviewOrderOutput {
  ok: boolean;
  confirmation_id: string | null;
  expires_at: string | null;
  delivery_address?: string | null;
  cart: CartState | null;
  high_value_reconfirm_required: boolean;
  warnings: string[];
  error: GuardrailError | null;
}

export interface PlaceOrderOutput {
  ok: boolean;
  order: OrderRecord | null;
  error: GuardrailError | null;
}

export interface CancelOrderOutput {
  ok: boolean;
  order: OrderRecord | null;
  error: GuardrailError | null;
}

export interface GroupMember {
  name: string;
  diet: DietType;
  allergens: string[];
}

export interface GroupOrderView {
  share_code: string;
  host_user_id: string | null;
  restaurant_id: string | null;
  restaurant_name: string | null;
  members: Array<{ name: string; member_id?: string; is_host?: boolean }>;
  member_session_token?: string | null;
  items: CartLine[];
  union_allergens: string[];
  strictest_diet: DietType;
  subtotal: number;
  total: number;
  status: string;
}

export interface AddGroupItemResponse {
  ok: boolean;
  group: GroupOrderView | null;
  error: GuardrailError | null;
}

export interface ToolTraceEntry {
  tool: string;
  arguments: Record<string, unknown>;
  latency_ms?: number;
  guardrail_status?: 'SAFE' | 'BLOCKED' | 'RUNNING';
  error_code?: string | null;
  preview?: string;
  intercepted_from?: string | null;
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  toolTrace: ToolTraceEntry[];
  preview?: PreviewOrderOutput | null;
  order?: OrderRecord | null;
  telemetry?: TurnTelemetry | null;
  error?: string | null;
  streaming?: boolean;
  voiceLatencies?: VoiceLatencies | null;
}

export interface VoiceLatencies {
  stt_ms: number;
  llm_ttft_ms: number;
  mcp_tool_ms: number;
  tts_ms: number;
  total_turn_ms: number;
  keyterms_count?: number;
  tts_error?: string | null;
}

export interface VoiceTurnResponse {
  reconfirmation_id?: string | null;
  transcript: string;
  reply: string;
  audio_base64: string | null;
  audio_mime_type: string;
  tts_error: string | null;
  stt_ms: number;
  llm_ttft_ms: number;
  mcp_tool_ms: number;
  tts_ms: number;
  total_turn_ms: number;
  keyterms_count: number;
  conversation_id: string | null;
  turn_number?: number | null;
  turn_limit?: number | null;
  tool_trace: ToolTraceEntry[];
  preview: PreviewOrderOutput | null;
  order: OrderRecord | null;
  telemetry: TurnTelemetry | null;
}

export interface ContextSuggestion {
  dish_id: string;
  name: string;
  restaurant_id: string;
  restaurant_name: string;
  cuisine: string;
  category: string;
  price: number;
  is_veg: boolean;
  jain_friendly: boolean;
  spice_level: number;
  rating: number;
  prep_time_min: number;
  allergens: string[];
  description_untrusted?: string;
  injection_sanitized?: boolean;
  match_score: number;
  context_reason: string;
}

export interface ContextSuggestionsResponse {
  city: string;
  meal_window: string;
  ist_time: string;
  weather: {
    city: string;
    temperature_c: number | null;
    weather_code: number | null;
    humidity_pct: number | null;
    condition: string;
    reason: string;
    source: string;
  };
  reason: string;
  tags: string[];
  suggestions: ContextSuggestion[];
}

export interface TelemetrySummary {
  total_turns: number;
  p50_total_ms: number;
  p95_total_ms: number;
  p50_ttft_ms: number;
  p95_ttft_ms: number;
  p50_mcp_ms: number;
  p95_mcp_ms: number;
  avg_prompt_tokens: number;
  avg_completion_tokens: number;
  total_cost_usd: number;
  total_cost_inr: number;
  avg_cost_inr: number;
  fallback_rate: number;
  total_guardrail_blocks: number;
  providers: Record<string, number>;
}

export interface BenchmarksResponse {
  available: boolean;
  error?: string;
  [key: string]: unknown;
}

export interface OrderStreamEvent {
  event?: string;
  order_id: string;
  restaurant_name: string;
  status: OrderStatus;
  eta_min: number;
  updated_at: string;
  status_history: Array<Record<string, unknown>>;
}
