/**
 * SSE 标准事件、工作台业务实体与前端 TypeScript 类型定义。
 */

export type SseEventType =
  | "agent_switch"
  | "thinking"
  | "progress"
  | "plan_update"
  | "travel_cards"
  | "chart_data"
  | "hitl_form"
  | "message"
  | "suggestions"
  | "interrupted"
  | "done"
  | "error";

export interface TravelLeg {
  leg_id: string;
  category: "FLIGHT" | "TRAIN";
  carrier_or_train_no: string;
  depart_time: string;
  arrive_time: string;
  duration_minutes: number;
  cabin_or_seat: string;
  price: number;
}

export interface HotelOption {
  hotel_id: string;
  hotel_name: string;
  brand: string;
  city: string;
  district: string;
  nightly_price: number;
  total_price: number;
  nights: number;
  is_corporate_agreed: boolean;
  rating: number;
}

export interface TripOption {
  option_id: string;
  option_hash: string;
  label: "最省钱" | "最省时" | "最合规" | "最舒适";
  outbound: TravelLeg;
  hotel: HotelOption;
  inbound: TravelLeg;
  total_price: number;
  total_duration_minutes: number;
  is_policy_compliant: boolean;
  compliance_notes: string[];
}

export interface ChartPayload {
  chart_id: string;
  type: "bar" | "line" | "pie";
  title: string;
  x_key: string;
  series: Array<{ dataKey: string; name: string; fill?: string; stroke?: string }>;
  data: Array<Record<string, string | number>>;
}

export interface HitlPayload {
  interrupt_id: string;
  ui_type: "select" | "confirm" | "form";
  title: string;
  description: string;
  tool_name: string;
  tool_args: Record<string, unknown>;
  action_hash: string;
  options?: TripOption[];
  waiting_for?: string;
  travel_order_id?: number;
  oa_external_id?: string;
}

export interface ConversationSummary {
  id: string;
  tenant_id: string;
  user_id: string;
  title: string;
  updated_at: string;
  created_at: string;
}

export interface UploadedFileMeta {
  file_id: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
  preview_url: string;
}

export interface BookingSegment {
  id: number;
  segment_no: number;
  category: string;
  city: string;
  vendor_name: string;
  amount: string | number;
  booking_status: string;
  external_order_no?: string | null;
  depart_date: string;
}

export interface TravelOrderRecord {
  id: number;
  order_no: string;
  user_id: string;
  dept_id: string;
  origin_city: string;
  dest_city: string;
  start_date: string;
  end_date: string;
  purpose: string;
  estimated_amount: string | number;
  status: string;
  oa_external_id?: string | null;
  version: number;
  bookings: BookingSegment[];
}

export interface ExpenseDraftRecord {
  id: number;
  draft_no: string;
  travel_order_id?: number | null;
  total_amount: string | number;
  erp_external_id?: string | null;
  status: string;
  invoices_json: Array<{
    invoice_no: string;
    invoice_date: string;
    merchant: string;
    category: string;
    amount: number;
    tax_amount: number;
    notes?: string;
    file_id?: string;
  }>;
  created_at: string;
}

export interface UserPreferenceRecord {
  id: number;
  pref_key: string;
  pref_value: string;
  source: "EXPLICIT" | "INFERRED";
  confidence: number;
  updated_at: string;
}

export interface PolicyRuleRecord {
  city_tier: string;
  flight_cabin: string;
  train_seat: string;
  hotel_limit_per_night: string | number;
  meal_allowance_per_day: string | number;
  local_transport_per_day: string | number;
  min_advance_booking_days: number;
  approval_threshold: string | number;
}
