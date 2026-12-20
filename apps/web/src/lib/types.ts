// Mirrors services/engine/valtrixo/api/schemas.py. Decimal values arrive as strings.

export type Timeframe = "1m" | "5m" | "15m" | "30m" | "1h" | "4h" | "1d" | "1w";
export const TIMEFRAMES: Timeframe[] = ["1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w"];

export type DataStatus = "ok" | "stale" | "incomplete" | "unavailable";
export type TimeframeStatus = "ok" | "stale" | "missing";

export interface Asset {
  symbol: string;
  base_asset: string;
  quote_asset: string;
  in_universe: boolean;
  universe_rank: number | null;
  exclusion_reason: string | null;
  listed_at: string | null;
  tick_size: string | null;
  step_size: string | null;
  min_notional: string | null;
}

export interface TimeframeHealth {
  status: TimeframeStatus;
  last_closed_open_time: number | null;
  forming_partial: boolean;
}

export interface Ticker {
  symbol: string;
  universe_rank: number | null;
  last_price: string | null;
  price_change_pct_24h: string | null;
  high_24h: string | null;
  low_24h: string | null;
  volume_24h: string | null;
  quote_volume_24h: string | null;
  bid_price: string | null;
  ask_price: string | null;
  spread_bps: string | null;
  data_status: DataStatus;
  timeframe_health: Partial<Record<Timeframe, TimeframeHealth>>;
  captured_at: string;
}

export interface TickerList {
  scanner_run_id: number | null;
  captured_at: string | null;
  age_seconds: number | null;
  is_stale: boolean;
  tickers: Ticker[];
}

export interface CandleRow {
  open_time: number;
  close_time: number;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
  quote_volume?: string;
  trades: number;
  source: "rest" | "ws" | "aggregated";
}

export interface FormingCandle {
  open_time: number;
  open: string;
  high: string;
  low: string;
  close: string;
  volume: string;
  trades: number;
  is_partial: boolean;
  updated_at: string;
}

export interface Candles {
  symbol: string;
  timeframe: Timeframe;
  candles: CandleRow[];
  forming: FormingCandle | null;
  data_status: TimeframeStatus;
}

export interface ScannerRun {
  id: number;
  started_at: string;
  finished_at: string | null;
  status: "running" | "completed" | "partial" | "failed";
  assets_scanned: number;
  assets_ok: number;
  assets_degraded: number;
  error: string | null;
}

export interface ScannerStatus {
  desired_state: "running" | "stopped";
  observed_state: "starting" | "running" | "degraded" | "stopped" | "error";
  worker_alive: boolean;
  worker_id: string | null;
  heartbeat_at: string | null;
  heartbeat_age_seconds: number | null;
  started_at: string | null;
  last_error: string | null;
  universe_size: number;
  details: {
    ws_connections?: number;
    ws_connected?: number;
    ws_reconnects?: number;
    weight_used_1m?: number;
    weight_budget_1m?: number;
    reconcile_backlog?: number;
    counters?: Record<string, number | string | null>;
    [key: string]: unknown;
  };
  last_run: ScannerRun | null;
}

export interface ApiError {
  error: { code: string; message: string };
}

export interface MarketStreamMessage {
  type: "snapshot" | "update";
  symbol: string;
  timeframe: Timeframe;
  closed: CandleRow[];
  forming: FormingCandle | null;
}
