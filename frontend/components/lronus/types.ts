export type AgentState = 'running' | 'stopped' | 'unknown';

export type Trade = {
  id?: number | string;
  trade_id?: number | string;
  symbol: string;
  side?: string;
  action?: string;
  status?: string;
  outcome?: string;
  entry_price?: number | string | null;
  exit_price?: number | string | null;
  size?: number | string | null;
  leverage?: number | string | null;
  pnl?: number | string | null;
  pnl_pct?: number | string | null;
  gross_pnl?: number | string | null;
  fees?: number | string | null;
  net_pnl?: number | string | null;
  tp_price?: number | string | null;
  sl_price?: number | string | null;
  confidence?: number | string | null;
  exit_reason?: string | null;
  duration_seconds?: number | string | null;
  hold_minutes?: number | string | null;
  sl_atr_ratio_at_entry?: number | string | null;
  sl_guard_triggered?: boolean | number | string | null;
  sl_pct_original?: number | string | null;
  mfe_pct?: number | string | null;
  mae_pct?: number | string | null;
  post_close_would_hit_tp?: boolean | number | string | null;
  post_close_entry_timing_issue?: boolean | number | string | null;
  signal_confidence?: number | string | null;
  rr_at_entry?: number | string | null;
  timeframe?: string | null;
  reason?: string | null;
  order_id?: string | null;
  entry_order_id?: string | null;
  created_at?: string | null;
  closed_at?: string | null;
  timestamp?: number | string | null;
};

export type Position = {
  id?: number | string;
  position_id?: number | string;
  symbol: string;
  side?: string;
  action?: string;
  direction?: string;
  entry_price?: number | string | null;
  avg_price?: number | string | null;
  current_price?: number | string | null;
  mark_price?: number | string | null;
  size?: number | string | null;
  vol?: number | string | null;
  leverage?: number | string | null;
  pnl?: number | string | null;
  unrealized_pnl?: number | string | null;
  unrealised_pnl?: number | string | null;
  pnl_pct?: number | string | null;
  tp_price?: number | string | null;
  sl_price?: number | string | null;
  liq_price?: number | string | null;
  margin?: number | string | null;
  opened_at?: string | null;
  created_at?: string | null;
  sl_guard_triggered?: boolean | number | string | null;
};

export type Metrics = {
  total_pnl?: number;
  gross_pnl?: number;
  fees?: number;
  net_pnl?: number;
  win_rate?: number;
  profit_factor?: number;
  open_trades?: number;
  closed_trades?: number;
  wins?: number;
  losses?: number;
};

export type EquityPoint = {
  index?: number;
  time?: string;
  timestamp?: string | number;
  pnl?: number;
  equity?: number;
  cumulative_pnl?: number;
};

export type KronosDecision = {
  id?: string | number;
  ts?: number | string;
  symbol: string;
  direction?: string;
  side?: string;
  confidence?: number | string | null;
  rr?: number | string | null;
  rr_at_entry?: number | string | null;
  horizon?: string | number | null;
  generated_trade?: boolean;
  filtered?: boolean;
  filter_reason?: string | null;
  reason?: string | null;
};

// PAPER_REALISM: FE_1 execution-quality types
export type ExecutionQualityTrade = {
  trade_id: string;
  symbol: string;
  side?: string | null;
  entry_price?: number | null;
  expected_entry_price?: number | null;
  slippage_bps?: number | null;
  fill_quality?: 'real' | 'estimated' | 'mixed' | string | null;
  depth_source?: 'ws_realtime' | 'atr_synthetic_depth' | 'heuristic_fallback' | string | null;
  partial_fill_count?: number | null;
  fee_paid?: number | null;
  funding_at_close?: number | null;
  realised_pnl?: number | null;
  net_pnl?: number | null;
  opened_at?: number | null;
  closed_at?: number | null;
};

export type ExecutionQualitySummary = {
  total_trades: number;
  avg_slippage_bps: number;
  avg_fill_quality: 'real' | 'estimated' | 'mixed' | string;
  partial_fill_rate: number;
  depth_source_breakdown: {
    ws_realtime: number;
    atr_synthetic_depth: number;
    heuristic_fallback: number;
  };
  avg_partial_fill_count: number;
  total_fees_paid: number;
  total_funding_paid: number;
  net_pnl_after_costs: number;
};

export type ExecutionQualityResponse = {
  session_id?: string | null;
  summary: ExecutionQualitySummary;
  trades: ExecutionQualityTrade[];
};

export type PaperStatusResponse = {
  session_id?: string | null;
  session_started_at?: number | null;
  running?: boolean;
};

// PAPER_REALISM: CMP_2 session comparison types
export type PaperSessionSummary = {
  session_id: string;
  started_at: number;
  ended_at?: number | null;
  // PAPER_REALISM: NOTE_3 session annotations shown across comparator and execution quality panels.
  label?: string | null;
  note?: string | null;
  updated_at?: number | null;
  initial_equity?: number | null;
  final_equity?: number | null;
  trade_count: number;
  gross_pnl: number;
  net_pnl: number;
  duration_minutes?: number | null;
  status: 'active' | 'closed';
};

export const num = (value: unknown, fallback = 0): number => {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return fallback;
};

export const boolish = (value: unknown): boolean => {
  if (value === true || value === 1) return true;
  if (typeof value === 'string') return ['true', '1', 'yes'].includes(value.toLowerCase());
  return false;
};

export const tradeKey = (trade: Trade): string =>
  String(trade.id ?? trade.trade_id ?? `${trade.symbol}-${trade.closed_at ?? trade.created_at ?? trade.timestamp ?? Math.random()}`);

export const sideOf = (item: { side?: unknown; action?: unknown; direction?: unknown }): 'long' | 'short' => {
  const side = String(item.side ?? item.action ?? item.direction ?? 'long').toLowerCase();
  return side.includes('short') || side === 'sell' ? 'short' : 'long';
};

export const netPnl = (trade: Trade): number => {
  const explicit = num(trade.net_pnl, Number.NaN);
  if (Number.isFinite(explicit)) return explicit;
  return num(trade.pnl, num(trade.gross_pnl) - Math.abs(num(trade.fees)));
};

export const pct = (value: number, digits = 1): string => `${(value * 100).toFixed(digits)}%`;

export const pctValue = (value: unknown, fallback = 0): number => {
  const n = num(value, Number.NaN);
  if (Number.isFinite(n)) return Math.abs(n) <= 1 ? n * 100 : n;
  return fallback;
};

export const money = (value: unknown, digits = 2): string => {
  const n = num(value);
  const sign = n > 0 ? '+' : '';
  return `${sign}${n.toFixed(digits)} USDT`;
};

export const price = (value: unknown): string => {
  const n = num(value);
  if (Math.abs(n) >= 1000) return n.toLocaleString(undefined, { maximumFractionDigits: 2 });
  if (Math.abs(n) >= 1) return n.toFixed(4);
  return n.toFixed(8);
};

export const shortTime = (value?: string | number | null): string => {
  if (!value) return '--';
  const date = typeof value === 'number' ? new Date(value > 10_000_000_000 ? value : value * 1000) : new Date(value);
  if (Number.isNaN(date.getTime())) return '--';
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
};

export const pnlClass = (value: unknown): string => (num(value) >= 0 ? 'text-emerald-300' : 'text-rose-300');

export const cardClass = 'border border-zinc-800 bg-zinc-950/80';
