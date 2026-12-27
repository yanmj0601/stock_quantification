export type Account = {
  key: string; name: string; version: string; description: string; symbols: string[]; benchmark: string;
  market: 'US' | 'CN'; capital: number; fee_bps: number; account_id: string | null; enabled: boolean;
  open_alerts: number; available: boolean; status: 'paused' | 'ready' | 'running' | 'waiting' | 'current' | 'error';
  message: string; checked_at: string | null; last_session: string | null; equity: number;
  daily_return: number | null; changed_at: string | null; changed_by: string | null;
};
type Position = { quantity: number; cost: number; close: number; value: number; profit: number; days: number; since: string };
type Order = { symbol: string; quantity: number; reason: string };
export type Fill = Order & { session: string; decision: string; side: 'buy' | 'sell'; price: number;
  amount: number; fee: number; profit: number | null };
export type Point = { session: string; equity: number; daily_return: number; benchmark: number };
type Day = Point & { recorded_at: string; cash: number; daily_pnl: number; realized: number;
  positions: Record<string, Position>; orders: Order[]; fills: Fill[]; notices: string[] };
export type Candle = { session: string; open: number; high: number; low: number; close: number };
export type Report = {
  alerts: {id: string; kind: string; message: string; occurrences: number; opened_at: string;
    updated_at: string; resolved_at: string | null; topic_id: string | null}[];
  account: Account; day: Day | null; curve: Point[]; fills: Fill[]; candles: Candle[];
  metrics: { drawdown: number; turnover: number; annualized: number | null;
    win_rate: number | null; payoff: number | null } | null;
};

export const num = (v?: number | null, digits = 2) => v == null ? '—' : v.toLocaleString('zh-CN',
  { minimumFractionDigits: digits, maximumFractionDigits: digits });
export const pct = (v?: number | null) => v == null ? '—' : `${v > 0 ? '+' : ''}${num(v * 100)}%`;
export const tone = (v?: number | null) => !v ? '' : v > 0 ? 'paper-positive' : 'paper-negative';
