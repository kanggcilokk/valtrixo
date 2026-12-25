import type { StrategyCategory } from "./strategies";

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

/** One decision of the engine in plain words, written by the owner's AI and checked against the engine's data. */
export interface Explanation {
  subject: string;
  created_at: string;
  provider: AIProvider;
  model: string;
  cached: boolean;
  short: string;
  why: string[];
  watch: string[];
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

export interface SystemConfig {
  timeframes: Timeframe[];
  quote_asset: string;
  universe_size: number;
  scanner_interval_minutes: number;
  scan_stale_after_seconds: number;
  version: string;
}

export interface RiskSettings {
  profile: string;
  trading_capital: string;
  risk_per_trade_pct: string;
  max_open_positions: number;
  daily_loss_limit_pct: string;
  min_risk_reward: string;
  max_portfolio_exposure_pct: string;
  consecutive_loss_warning: number;
  fee_rate_pct: string;
  slippage_bps: string;
  futures_fee_rate_pct: string;
  futures_maker_fee_pct: string;
  max_leverage: number;
  maintenance_margin_pct: string;
  updated_at: string;
}

export type RiskSettingsInput = Omit<RiskSettings, "profile" | "updated_at">;
export type Market = "spot" | "futures";
export type Side = "long" | "short";

export interface RiskAlert {
  level: "info" | "warning" | "danger";
  message: string;
}

export interface RiskStatus {
  settings: RiskSettings;
  open_positions: number;
  open_exposure: string;
  exposure_pct: string | null;
  realized_pnl_today: string;
  daily_loss_used_pct: string | null;
  consecutive_losses: number;
  open_without_stop: number;
  alerts: RiskAlert[];
}

export interface RiskTarget {
  price: string;
  reward_per_unit: string;
  risk_reward: string;
  profit: string;
}

export interface RiskCalculation {
  symbol: string;
  status: "ok" | "blocked";
  quantity: string;
  notional: string;
  risk_budget: string;
  risk_amount: string;
  risk_pct_of_capital: string;
  price_risk_per_unit: string;
  loss_per_unit: string;
  estimated_costs_if_stopped: string;
  exposure_after_pct: string;
  primary_risk_reward: string | null;
  targets: RiskTarget[];
  caps_applied: string[];
  reasons: string[];
  warnings: string[];
  inputs: {
    capital: string;
    risk_per_trade_pct: string;
    fee_rate_pct: string;
    slippage_bps: string;
    spread_bps: string | null;
    step_size: string | null;
    min_qty: string | null;
    min_notional: string | null;
    tick_size: string | null;
    open_positions: number;
    open_exposure: string;
    realized_pnl_today: string;
    consecutive_losses: number;
  };
  market?: Market;
  side?: Side;
  futures?: {
    leverage: number;
    max_leverage: number;
    max_safe_leverage: number;
    margin: string;
    margin_budget: string;
    liquidation_price: string;
    liquidation_distance_pct: string;
    stop_distance_pct: string;
    maker_fee_pct: string;
    maintenance_margin_pct: string;
  } | null;
}

export interface JournalEntry {
  id: number;
  symbol: string;
  status: "open" | "closed";
  is_paper: boolean;
  signal_id?: number | null;
  mode_trade_id?: number | null;
  follows?: string | null;
  market: Market;
  side: Side;
  leverage: number | null;
  margin: string | null;
  funding: string;
  entry_time: string;
  entry_price: string;
  quantity: string;
  notional: string;
  stop_loss: string | null;
  take_profit: string | null;
  exit_time: string | null;
  exit_price: string | null;
  fees: string;
  realized_pnl: string | null;
  initial_risk: string | null;
  r_multiple: string | null;
  holding_hours: string | null;
  setup: string | null;
  notes: string | null;
  tags: string[];
  created_at: string;
  updated_at: string;
}

export interface JournalStats {
  closed_trades: number;
  wins: number;
  losses: number;
  breakeven: number;
  win_rate_pct: string | null;
  gross_profit: string;
  gross_loss: string;
  net_pnl: string;
  profit_factor: string | null;
  average_win: string | null;
  average_loss: string | null;
  expectancy: string | null;
  average_r: string | null;
  average_holding_hours: string | null;
  current_loss_streak: number;
  longest_loss_streak: number;
}

export interface JournalList {
  entries: JournalEntry[];
  stats: JournalStats;
}

// ------------------------------------------------------------------------------------ backtesting
export type StopMode = "pct" | "atr" | "structure";

export interface ExitPlan {
  stop_pct: number;
  /** pct targets above the entry, or R multiples when targets_in_r */
  take_profits: { pct: number; fraction: number }[];
  trail_pct: number | null;
  breakeven_after_tp1: boolean;
  max_hold_hours: number;
  stop_mode?: StopMode;
  atr_mult?: number;
  targets_in_r?: boolean;
  /** trailing distance as a multiple of ATR (instead of trail_pct) */
  trail_atr_mult?: number | null;
}

/** Exit-plan combinations for grid, out-of-sample and walk-forward runs. */
export interface GridSpecIn {
  stop_mode?: StopMode;
  stop_pcts?: (number | null)[];
  tp1_pcts?: (number | null)[];
  tp2_multiples?: (number | null)[];
  trail_pcts?: (number | null)[];
  max_hold_hours?: (number | null)[];
  atr_mults?: (number | null)[];
  /** null = no fixed target */
  tp1_rs?: (number | null)[];
  trail_atr_mults?: (number | null)[];
}

export interface StrategyInfo {
  key: string;
  name: string;
  version: string;
  description: string;
  rules: string[];
  params: Record<string, number>;
  entry_timeframe: string;
  default_preset: string;
  side: Side;
  markets: Market[];
  /** the strategy's own combinations to try, when it has them */
  grid?: GridSpecIn | null;
  category?: StrategyCategory;
}

export interface StrategiesResponse {
  strategies: StrategyInfo[];
  presets: Record<string, ExitPlan>;
  preset_labels: Record<string, string>;
  default_grid: GridSpecIn;
  modes: string[];
  warmup_days: number;
}

export interface BacktestHeadline {
  trades: number;
  win_rate_pct: number | null;
  total_return_pct: number | null;
  max_drawdown_pct: number | null;
  profit_factor: number | null;
  expectancy_r: number | null;
}

export interface BacktestRunSummary {
  id: number;
  status: "queued" | "running" | "completed" | "failed";
  mode: string;
  strategy: string;
  strategy_version: string;
  symbols: string[];
  period_start: string;
  period_end: string;
  preset: string | null;
  market?: Market;
  progress: string | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  headline: BacktestHeadline | null;
}

export type BacktestMetrics = BacktestHeadline & {
  wins: number;
  losses: number;
  cagr_pct: number | null;
  final_equity: number | null;
  net_profit: number | null;
  max_drawdown_days: number | null;
  expectancy: number | null;
  expectancy_pct: number | null;
  avg_win_pct: number | null;
  avg_loss_pct: number | null;
  best_trade_pct: number | null;
  worst_trade_pct: number | null;
  max_consecutive_losses: number;
  sharpe: number | null;
  sortino: number | null;
  avg_hold_hours: number | null;
  max_hold_hours: number | null;
  time_in_market_pct: number | null;
  trades_per_week: number | null;
  total_fees: number | null;
  total_slippage: number | null;
  costs_pct_of_gross_profit: number | null;
  expectancy_r_gross?: number | null;
  profit_factor_gross?: number | null;
  cost_per_trade_r?: number | null;
  net_profit_gross_approx?: number | null;
  patterns_found?: number;
  total_funding?: number;
  market?: Market;
  target_hit_rate_pct: Record<string, number | null>;
  exit_reasons: Record<string, number>;
  skipped_signals: Record<string, number>;
  signals_found?: number;
  by_symbol: Record<string, { trades: number; wins: number; pnl: number | null; win_rate_pct: number | null }>;
  period_days: number | null;
  warnings: string[];
};

export interface BacktestTradeRow {
  symbol: string;
  entry_time: string;
  entry_price: string;
  exit_time: string | null;
  exit_price: string | null;
  quantity: string;
  pnl: string | null;
  r_multiple: string | null;
  fees: string;
  exit_reason: string | null;
  details: {
    pnl_pct: number;
    hold_hours: number;
    targets_hit: string[];
    reasons: string[];
    mfe_pct: number;
    mae_pct: number;
  };
}

export interface PatternRow {
  pattern: string;
  context: "all" | "uptrend";
  count: number;
  up_first_pct: number | null;
  down_first_pct: number | null;
  timeout_pct: number | null;
  avg_result_after_costs_pct: number | null;
  avg_24h_move_pct: number | null;
  edge_vs_baseline_pp: number | null;
}

export interface HoldBenchmark {
  return_pct: number;
  max_drawdown_pct: number;
  symbols: string[];
}

export interface BacktestBenchmarks {
  start_ms: number;
  end_ms: number;
  strategy: {
    trades: number;
    expectancy_r: number | null;
    total_return_pct: number | null;
    max_drawdown_pct: number | null;
  };
  btc_hold: HoldBenchmark | null;
  basket_hold: HoldBenchmark | null;
  random: {
    runs: number;
    avg_trades: number;
    expectancy_r_mean: number;
    expectancy_r_best: number;
    total_return_pct_mean: number;
    beaten: number | null;
  } | null;
}

export interface BacktestReport {
  notes?: string[];
  benchmarks?: BacktestBenchmarks;
  pattern_report?: {
    barrier_pct: number;
    horizon_hours: number;
    round_trip_cost_pct: number;
    patterns_found: number;
    rows: PatternRow[];
    how_to_read: string;
  };
  holdout?: {
    start_ms: number;
    end_ms: number;
    plan_label: string;
    metrics: Partial<BacktestMetrics>;
  };
  chosen_label?: string;
  grid?: { label: string; score: number | null; metrics: Partial<BacktestMetrics> }[];
  folds?: {
    fold: number;
    test_start_ms: number;
    test_end_ms: number;
    chosen_label: string;
    ranked: boolean;
    train_expectancy_r: number | null;
    test: Partial<BacktestMetrics>;
  }[];
  split_ms?: number;
  in_sample?: { best: Partial<BacktestMetrics> | null };
  data_quality?: Record<string, { files: number; missing_files: number; missing_bars: number; gaps: number }>;
  symbols_tested?: string[];
  config?: {
    exit_plan: ExitPlan;
    initial_equity: number;
    risk_per_trade_pct: number;
    max_open_positions: number;
    fee_rate_pct: number;
    slippage_bps: number;
    spread_bps: number;
    min_notional: number;
    market?: Market;
    maker_fee_pct?: number | null;
    max_leverage?: number;
  };
}

export interface BacktestDetail extends BacktestRunSummary {
  parameters: Record<string, unknown>;
  cost_model: Record<string, number>;
  data_fingerprint: string | null;
  metrics: BacktestMetrics | null;
  report: BacktestReport | null;
  equity_curve: [number, number][];
  trades_total: number;
  trades: BacktestTradeRow[];
}

// ------------------------------------------------------------------------------------- AI analyst
export type AIProvider = "openai" | "anthropic";

export interface AIProviderStatus {
  provider: AIProvider;
  configured: boolean;
  key_hint: string | null;
  model: string | null;
  updated_at: string | null;
  suggested_models: string[];
}

export interface AISettings {
  active_provider: AIProvider | null;
  language: "id" | "en";
  daily_request_limit: number;
  max_output_tokens: number;
  used_today: number;
  encryption_ready: boolean;
  providers: AIProviderStatus[];
}

export interface AIPrediction {
  id: number;
  created_at: string;
  provider: AIProvider;
  model: string;
  symbol: string;
  data_as_of: string | null;
  price_at_request: string | null;
  status: "accepted" | "rejected" | "wait" | "error";
  action: "BUY" | "WAIT" | null;
  confidence: number | null;
  entry: string | null;
  stop_loss: string | null;
  take_profits: { price: number; sell_percent: number }[];
  max_hold_hours: string | null;
  summary: string | null;
  reasons: string[];
  risks: string[];
  invalidation: string | null;
  check_reasons: string[];
  check_warnings: string[];
  sizing: {
    quantity: string;
    notional: string;
    risk_amount: string;
    risk_pct_of_capital: string;
    stop_pct: number;
    targets: { price: string; pct: number; risk_reward: string; profit: string }[];
  } | null;
  input_tokens: number | null;
  output_tokens: number | null;
  latency_ms: number | null;
  error: string | null;
  outcome: string | null;
  outcome_at: string | null;
  outcome_return_pct: string | null;
  mfe_pct: string | null;
  mae_pct: string | null;
}

export interface AIModelStats {
  requests: number;
  buy_accepted: number;
  buy_rejected: number;
  wait: number;
  errors: number;
  tp1: number;
  stop: number;
  expired: number;
  open: number;
  resolved: number;
  tp1_rate_pct: number | null;
  avg_return_pct: number | null;
  total_return_pct: number | null;
  avg_confidence_winners: number | null;
  avg_confidence_losers: number | null;
}

export interface AIPredictionList {
  predictions: AIPrediction[];
  stats: Record<string, AIModelStats>;
}

// ---------------------------------------------------------------------------------- live signals
export type SignalState =
  | "PENDING_ENTRY"
  | "ACTIVE"
  | "TRIGGERED"
  | "TP1"
  | "TP2"
  | "TP3"
  | "COMPLETED"
  | "STOPPED"
  | "EXPIRED"
  | "INVALIDATED"
  | "CANDIDATE";

/** Where a score of 0 to 100 comes from. It compares setups; it is not a chance of winning. */
export interface ScoreCard {
  total: number;
  parts: { code: string; label: string; points: number; max: number; note: string }[];
}

export interface SignalSizing {
  status: "ok" | "blocked";
  quantity: string;
  notional: string;
  risk_amount: string;
  nominal_capital: boolean;
  reasons: string[];
  warnings: string[];
  targets: { price: string; risk_reward: string }[];
  // futures only
  leverage?: number;
  max_safe_leverage?: number;
  max_leverage?: number;
  margin?: string;
  liquidation_price?: string;
  liquidation_distance_pct?: string;
  funding_per_8h?: string | null;
  mark_price?: number;
  funding_rate?: number;
  paper?: { quantity: string; leverage: number; margin: string; liquidation_price: string };
}

export type MarketTrend = "bullish" | "bearish" | "sideways";
export type MarketVolatility = "high" | "normal" | "low";
export type PermitVerdict = "passed" | "candidate" | "failed" | "few";
export type PermitCheck = "enough" | "double_cost" | "both_halves" | "better_than_random" | "older_years" | "not_luck";

/** One strategy in one kind of market, from the weekly test. */
export interface Permit {
  market: "spot" | "futures";
  strategy_key: string;
  strategy_name: string;
  /** A detector: found, followed and tested, and used by nothing. */
  recorded_only: boolean;
  side: "long" | "short" | "both";
  kind: "trend" | "volatility";
  regime: MarketTrend | MarketVolatility;
  verdict: PermitVerdict;
  trades: number;
  weeks: number;
  mean_r: number | null;
  low_r: number | null;
  win_rate: number | null;
  random_r: number | null;
  /** null: it cannot be told. */
  checks: Record<PermitCheck, boolean | null>;
  details: {
    periods: number;
    days: number;
    double_cost_r: number | null;
    halves_r: (number | null)[];
    older: { trades: number; mean_r: number | null; double_cost_r: number | null } | null;
  };
}

export interface PermitsResponse {
  enabled: boolean;
  /** The run that is going on, or the last one when it failed. */
  run: { state: "running" | "failed"; stage: string; error: string | null; updated_at: string } | null;
  version: string;
  measured_at: string | null;
  data_from: string | null;
  data_to: string | null;
  older_measured: string[];
  now: { market: "spot" | "futures"; closes_at: string; trend: MarketTrend; volatility: MarketVolatility; unstable: boolean }[];
  permits: Permit[];
}

/** What the Risk Engine said of a live signal; null when it did not look at it. */
export interface RiskVerdict {
  version: string;
  held: boolean;
  told: boolean;
  reasons: { code: string; text: string }[];
  warnings: string[];
  before_pct?: string;
  after_pct?: string | null;
  limit_pct?: string;
}

export interface RiskPosition {
  source: "journal" | "portfolio" | "signal";
  symbol: string;
  market: "spot" | "futures";
  value: string;
  /** null: unknown, there is no stop. */
  risk: string | null;
  risk_pct: string | null;
  ref: number | null;
}

export interface RiskDirection {
  side: "long" | "short";
  used_pct: string;
  used: string;
  limit_pct: string;
  holds: { code: string; text: string }[];
  positions: RiskPosition[];
}

export interface RiskResults {
  signals: number;
  finished: number;
  enough: boolean;
  wins: number;
  average_r: number | null;
}

export interface RiskEngineOverview {
  enabled: boolean;
  version: string;
  at: string;
  capital: string;
  directions: RiskDirection[];
  daily: { realized: string; lost: string; limit: string; limit_pct: string; open_losses: string };
  exposure: { value: string; pct: string; limit_pct: string; long_term: string; long_term_coins: string[] };
  warnings: string[];
  signals: {
    id: number;
    symbol: string;
    market: "spot" | "futures";
    side: "long" | "short";
    strategy_name: string;
    at: string;
    state: SignalState;
    result_r: string | null;
    held: boolean;
    reasons: { code: string; text: string }[];
    after_pct: string | null;
  }[];
  results: { held: RiskResults; passed: RiskResults; reasons: Record<string, number> };
}

export interface LiveSignal {
  id: number;
  symbol: string;
  strategy: string;
  strategy_name: string;
  strategy_version: string;
  state: SignalState;
  market: Market;
  side: Side;
  created_at: string;
  data_as_of: string;
  expires_at: string | null;
  source: "strategy" | "engine";
  engine_version: string | null;
  entry_low: string | null;
  entry_high: string | null;
  entry_until: string | null;
  score: number;
  score_breakdown: ScoreCard | null;
  forecast: {
    agreement: "with" | "against" | "none";
    ranges: { horizon: string; lower_pct: number; upper_pct: number; edge: boolean; direction: string | null }[];
  } | null;
  risks: string[];
  closed_at: string | null;
  price_at_signal: string | null;
  entry_price: number | null;
  stop_loss: string | null;
  current_stop: number | null;
  take_profits: string[];
  risk_reward: string | null;
  exit_plan: ExitPlan;
  exit_plan_label: string | null;
  sizing: SignalSizing | null;
  risk_engine: RiskVerdict | null;
  explanation: string;
  timeframe_confirmation: Record<string, boolean | string>;
  targets_hit: string[];
  result_r: string | null;
  result_pct: string | null;
  paper_journal_id: number | null;
  ai: { id: number; action: string; status: string; confidence: number | null; summary: string | null; model: string } | null;
}

export interface SignalStats {
  signals: number;
  open: number;
  closed: number;
  wins: number;
  total_r: number;
  win_rate_pct: number | null;
  avg_r: number | null;
}

export interface SignalList {
  signals: LiveSignal[];
  stats: Record<string, SignalStats>;
}

export interface SignalDetail extends LiveSignal {
  events: { from_state: string | null; to_state: string; occurred_at: string; price: string | null; reason: string }[];
  indicator_snapshot: Record<string, number | null>;
}

export interface LiveStrategy {
  key: string;
  name: string;
  version: string;
  entry_timeframe: string;
  side: Side;
  market: Market;
  markets: Market[];
  category?: StrategyCategory;
  enabled: boolean;
  exit_plan: ExitPlan;
  exit_plan_label: string;
  paper_trading: boolean;
  ai_second_opinion: boolean;
  alerts: boolean;
}

export interface LiveStrategiesResponse {
  strategies: LiveStrategy[];
  presets: Record<string, string>;
  engine: {
    last_bar_open: string | null;
    last_run_at: string | null;
    last_error: string | null;
    details: {
      updated?: number;
      closed?: number;
      new_signals?: number;
      stale?: string[];
      futures_stale?: string[];
      futures_skipped?: string[];
      futures_error?: string | null;
    };
  };
}

export interface AlertSettings {
  telegram_configured: boolean;
  token_hint: string | null;
  chat_id: string | null;
  enabled: boolean;
  notify_signals: boolean;
  notify_exits: boolean;
  notify_decisions: boolean;
  notify_weekly: boolean;
  notify_trial: boolean;
  /** One switch per signal category: HIGH CONVICTION, OPPORTUNITY and WATCHLIST. */
  notify_high: boolean;
  notify_chance: boolean;
  notify_watch: boolean;
  /** Whether the server sorts setups into categories at all (CATEGORIES_ENABLED). */
  categories_enabled: boolean;
  encryption_ready: boolean;
  chat_name?: string;
}

// ------------------------------------------------------------------------------------- decision engine
export type DecisionWord =
  | "BUY"
  | "LONG"
  | "SHORT"
  | "WAIT"
  | "HOLD"
  | "PARTIAL_SELL"
  | "FULL_SELL"
  | "HOLD_LONG"
  | "HOLD_SHORT"
  | "CLOSE_LONG"
  | "CLOSE_SHORT";

export interface Decision {
  market: "spot" | "futures";
  symbol: string;
  kind: "pair" | "holding" | "position";
  ref_id: number;
  decision: DecisionWord;
  since: string;
  data_as_of: string;
  late: boolean;
  price: string | null;
  score: number | null;
  signal_id: number | null;
  reasons: string[];
  risks: string[];
  details: {
    line?: number | null;
    line_source?: "owner" | "auto" | "journal" | null;
    /** What the coin is held for, on advice that follows no signal; null when that was not chosen. */
    purpose?: Purpose | null;
    target?: number | null;
    sell_pct?: number | null;
    quantity?: string;
    side?: "long" | "short";
    entry?: number;
    leverage?: number | null;
    result_pct?: number;
    /** Set when the advice follows a signal: its mode, and the levels worked out from the owner's entry. */
    mode?: string;
    term?: "days" | "weeks" | "trend";
    stage?: string;
    stop?: number | null;
    targets?: number[];
    hits?: string[];
    best?: { strategy: string; strategy_name: string; side: "long" | "short"; score: ScoreCard; record: string };
  };
}

export interface DecisionList {
  enabled: boolean;
  engine_version: string;
  min_score: number;
  last_run_at: string | null;
  last_error: string | null;
  records_ready: { spot: boolean; futures: boolean };
  decisions: Decision[];
}

export interface DecisionEvent {
  kind: Decision["kind"];
  ref_id: number;
  from_decision: DecisionWord | null;
  to_decision: DecisionWord | null;
  occurred_at: string;
  price: string | null;
  reasons: string[];
  engine_version: string;
}

export interface SetupStats {
  trades: number;
  weeks: number;
  mean_r: number | null;
  low_r: number | null;
  win_rate: number | null;
  profit_factor: number | null;
}

export interface StrategyRecord extends SetupStats {
  strategy_key: string;
  name: string;
  side: "long" | "short";
  tier: "proven" | "trial" | "losing" | "unmeasured";
}

export interface HoldResult {
  return_pct?: number;
  max_drawdown_pct?: number;
}

export interface EngineReport {
  from: number;
  to: number;
  engine: SetupStats & Required<HoldResult>;
  every_setup: SetupStats & Required<HoldResult>;
  hold_btc: HoldResult;
  hold_basket: HoldResult;
  curve: [number, number][];
  coins: number;
  delisted_coins: number;
  delisted_known: boolean;
  setups: number;
  max_open: number;
  max_value?: number; // of all positions together, as a multiple of the capital; absent in older tests
  risk_pct: number;
  min_score: number;
  min_reward_risk: number;
}

export interface RecordsResponse {
  engine_version: string;
  evaluation: ModelsStatus["training"];
  markets: {
    market: "spot" | "futures";
    measured_at: string | null;
    data_from: string | null;
    data_to: string | null;
    records: StrategyRecord[];
    report: EngineReport | null;
  }[];
}

/** One account's result over a period. */
export interface AccountFigures {
  return_pct: number;
  yearly_pct: number;
  max_drawdown_pct: number;
}

export type ModeCheck = "enough" | "double_cost" | "better_than_btc" | "both_halves" | "potential_right" | "better_than_random" | "older_years";

/** The test of a short-term mode on the years before the weekly one. */
export interface OlderYears {
  from: number;
  to: number;
  account: AccountFigures & { taken: number };
  double_cost: AccountFigures;
  trades: number;
  coins: number;
  delisted_coins: number;
  hold_btc: HoldResult;
  hold_basket: HoldResult;
  years: { year: number; return_pct: number; btc_pct: number | null }[];
  random: { beaten: number; return_pct: number } | null;
  /** Share of random accounts beaten when both periods are taken together. */
  together_beaten: number | null;
}

/** The test of one trading mode on history. */
export interface ModeReport {
  mode: string;
  term: "days" | "weeks" | "trend";
  side: "long" | "short" | "both";
  compare_with: string | null;
  from: number;
  to: number;
  verdict: "proven" | "paper" | "failed";
  /** It failed, and still runs on PAPER: only the figures its signals would give were not right. */
  unproven?: boolean;
  checks: { code: ModeCheck; passed: boolean }[];
  account: AccountFigures & { taken: number; used_pct: number };
  double_cost: AccountFigures;
  /** After Indonesia's tax on every sale, at a licensed exchange and abroad. Missing in older results. */
  after_tax?: Record<"local" | "abroad", AccountFigures & { tax_pct: number }>;
  halves: AccountFigures[];
  without_best: AccountFigures & { left_out: number };
  /** Accounts with the same coins and exits that got in at random moments. Only for short-term candidates. */
  random: { accounts: number; beaten: number; return_pct: number; best_return_pct: number } | null;
  /** The same test on the years before; null for long-term modes and as long as it has not been measured. */
  older?: OlderYears | null;
  /** BTC against its 200-day average when the test ran. */
  market: { strong: boolean; distance_pct: number; since: number } | null;
  /** The days after the data that the rule was chosen on. */
  unseen: (AccountFigures & { from: number; taken: number }) | null;
  /** Only the most traded so many coins of the month; null: every coin that counts. */
  largest: number | null;
  monthly_low_pct: number | null;
  monthly_low_strict_pct: number | null;
  hold_btc: HoldResult & { yearly_pct: number };
  hold_basket: HoldResult;
  years: { year: number; return_pct: number; btc_pct: number | null }[];
  trades: number;
  /** For a mode with morning orders: how many there were, and how many were hit. ``signals``: bought without one. */
  orders?: { placed: number; hit: number; days: number; days_share: number; per_day: number | null; signals: number } | null;
  still_open: number;
  win_rate: number | null;
  average_pct: number | null;
  profit_factor: number | null;
  potential: {
    trades: number;
    stop_pct: number;
    win: number;
    up_pct: [number, number];
    down_pct: [number, number];
    up_days: [number, number];
    down_days: [number, number];
    average_pct: number;
  } | null;
  potential_check: {
    trades: number;
    win_said: number;
    win_real: number;
    average_said_pct: number;
    average_real_pct: number;
    up_inside: number | null;
    up_days_inside: number | null;
    down_inside: number | null;
  } | null;
  curve: [number, number][];
  coins: number;
  delisted_coins: number;
  delisted_known: boolean;
}

/** What the guard found at its last check, and the state of the backups. */
export interface GuardState {
  active: boolean;
  checked_at: string | null;
  problems: { code: string; text: string; since: string; told: boolean }[];
  outside: boolean;
  outside_error: string | null;
  backup: { at: string | null; bytes: number | null; copies: boolean; copy_at: string | null; copy_error: string | null };
}

/** A signal that a real trade can say it follows. */
export interface Linkable {
  id: number;
  mode: string;
  term: "days" | "weeks" | "trend";
  market: "spot" | "futures";
  symbol: string;
  side: "long" | "short";
  state: "waiting" | "open" | "closed" | "missed";
  signal_at: string;
  price: number;
  stop: number | null;
  /** What the owner holds because of it now. */
  held: number;
}

/** A PAPER trade of a trading mode. Nothing was bought. */
export interface PaperTrade {
  id: number;
  market: "spot" | "futures";
  symbol: string;
  side: "long" | "short";
  state: "waiting" | "open" | "closed" | "missed";
  signal_at: string;
  /** Waiting: the entry ends then. Open: a short-term trade is closed then at the latest. */
  until: string | null;
  price: number;
  /** It starts as a buy order that waits at ``price`` and pays ``limit`` at most. */
  order: boolean;
  limit: number | null;
  share_pct: number;
  entry_price: number | null;
  stop: number | null;
  targets: number[];
  hits: string[];
  potential: { up_pct: [number, number]; down_pct: [number, number]; up_days: [number, number]; down_days: [number, number]; win: number; trades: number } | null;
  exit_at: string | null;
  exit_price: number | null;
  exit_reason: string | null;
  result_pct: number | null;
  /** The owner recorded a position of their own that follows it. */
  followed: boolean;
}

/** One condition before real money. ``met`` is null while it cannot be judged. */
export interface PaperNeed {
  code: "history" | "days" | "trades" | "average" | "fall";
  met: boolean | null;
  have: number | null;
  need: number | null;
}

export interface PaperMode {
  mode: string;
  market: "spot" | "futures";
  term: "days" | "weeks" | "trend";
  /** How often it looks for new trades. */
  every_hours: number;
  /** It waits for a healthy market. */
  filtered: boolean;
  /** May open trades. False for a version that another one replaced. */
  active: boolean;
  passed: boolean;
  started_at: string | null;
  checked: string | null;
  strong: boolean | null;
  distance_pct: number | null;
  since: string | null;
  note: string | null;
  results: { closed: number; win_rate: number | null; average_pct: number | null; return_pct: number; max_drawdown_pct: number };
  expected: { win_rate?: number; average_pct?: number; yearly_pct?: number; max_drawdown_pct?: number } | null;
  /** Every condition in ``needs`` holds. */
  ready: boolean;
  needs: PaperNeed[];
  /** This morning's buy orders that have not been hit, and the morning they are from. */
  orders: PaperTrade[];
  listed_at: string | null;
  running: PaperTrade[];
  finished: PaperTrade[];
}

/** BTC or ETH by the rule of the mode that is long or short. The prices are for a daily close, with today's averages. */
export interface TrendCoin {
  symbol: string;
  at: string;
  close: number;
  averages: { days: number; value: number; side: "long" | "short" }[];
  /** All averages on one side. */
  agreed: "long" | "short" | null;
  /** For so many daily closes in a row. */
  agreed_days: number;
  /** Too many of them to join the trend now. */
  late: boolean;
  long_above: number | null;
  short_below: number | null;
  out_long: number | null;
  out_short: number | null;
}

export interface PaperResponse {
  enabled: boolean;
  version: string;
  modes: PaperMode[];
  trend: TrendCoin[];
  /** The buys that the BTC filter holds back, followed apart from the modes. */
  trials: PaperMode[];
}

export interface ModesResponse {
  version: string;
  evaluation: ModelsStatus["training"];
  measured_at: string | null;
  modes: ModeReport[];
}

export interface PaperResults {
  signals: number;
  waiting: number;
  running: number;
  no_entry: number;
  trades: number;
  enough: boolean;
  total_r: number;
  win_rate: number | null;
  mean_r: number | null;
  low_r: number | null;
  profit_factor: number | null;
  max_drawdown_r: number;
}

export interface SignalPerformance {
  engine_version: string;
  needed: number;
  paper_days: number;
  started_at: string | null;
  days: number | null;
  markets: Record<"spot" | "futures", PaperResults>;
  strategies: { market: "spot" | "futures"; strategy_key: string; name: string; signals: number; trades: number; total_r: number }[];
}

export interface NotificationRow {
  id: number;
  created_at: string;
  sent_at: string | null;
  kind: "signal" | "exit" | "decision" | "health" | "weekly" | "trial" | "high" | "chance" | "watch";
  market: string | null;
  symbol: string | null;
  text: string;
  status: "queued" | "sent" | "failed" | "muted";
  attempts: number;
  error: string | null;
}

// ------------------------------------------------------------------------------------------- portfolio
export type PortfolioKind = "BUY" | "SELL" | "DEPOSIT" | "WITHDRAW";

export interface PortfolioAudit {
  action: "create" | "edit" | "reverse";
  at: string;
  reason: string | null;
  before: Record<string, string | null> | null;
  after: Record<string, string | null>;
}

/** One transaction the owner recorded. Never deleted: a mistake is reversed or edited, both audited. */
export interface PortfolioTransaction {
  id: number;
  kind: PortfolioKind;
  asset: string;
  quantity: string;
  price: string | null;
  total: string | null;
  fee: string;
  fee_asset: string | null;
  fee_usdt: string | null;
  fee_usdt_source: "usdt" | "coin" | "auto" | "manual" | null;
  executed_at: string;
  note: string | null;
  status: "active" | "reversed";
  reversed_at: string | null;
  reverse_reason: string | null;
  mode_trade_id: number | null;
  /** The mode of the signal it follows. */
  follows: string | null;
  created_at: string;
  updated_at: string;
  audit: PortfolioAudit[];
}

export interface PortfolioTransactionList {
  transactions: PortfolioTransaction[];
}

export interface PortfolioHolding {
  asset: string;
  tracked: boolean;
  quantity: string;
  avg_cost: string | null;
  cost: string;
  price: string | null;
  price_source: "binance" | "stored" | null;
  price_at: string | null;
  market_value: string | null;
  unrealized_pnl: string | null;
  unrealized_pct: string | null;
  realized_pnl: string;
  fees_usdt: string;
  allocation_pct: string | null;
  buys: number;
  sells: number;
  first_at: string | null;
  last_at: string | null;
  note: string | null;
  invalidation_price: string | null;
  /** What it is held for; null until the owner chose. */
  purpose: Purpose | null;
}

export type Purpose = "short" | "long" | "keep";

export interface CoinOutlook {
  asset: string;
  /** The last daily close, which the ranges start from. */
  price: number | null;
  volatility_pct: number | null;
  market: { kind: "healthy" | "cheap" | "weak" | "unknown"; hold: boolean; since: string; distance_pct: number; mvrv: number | null } | null;
  ranges: { days: number; low: number; high: number; inside: number }[];
  fundamentals: {
    as_of: string;
    market_cap: number | null;
    size: "large" | "medium" | "small" | null;
    supply_change_pct: number | null;
    active_addresses: number | null;
    active_change_pct: number | null;
    mvrv: number | null;
  } | null;
  /** The long-term rule's newest history test on this server. */
  test: {
    verdict: "passed" | "failed";
    checks: { code: "enough" | "middle" | "worst" | "general" | "halves"; passed: boolean }[];
    from: number;
    to: number;
    buys: number;
    coins: number;
    ways: Partial<Record<"hold" | "general" | "long", { average_pct: number; middle_pct: number; worst_tenth_pct: number; won: number; fall_pct: number }>>;
    spells: { at: number; price: number; after_pct: Partial<Record<"90" | "180" | "365", number>>; deepest_pct: number | null }[];
  } | null;
}

export interface PortfolioOverview {
  as_of: string;
  invested: string;
  market_value: string;
  usdt_balance: string;
  total_value: string;
  realized_pnl: string;
  unrealized_pnl: string;
  unrealized_pct: string | null;
  fees_usdt: string;
  deposited: string;
  withdrawn: string;
  usdt_allocation_pct: string | null;
  complete: boolean;
  holdings: PortfolioHolding[];
  closed: PortfolioHolding[];
  warnings: { level: "info" | "warning"; message: string }[];
}

export interface PortfolioAssetDetail {
  holding: PortfolioHolding;
  transactions: PortfolioTransaction[];
}

// ------------------------------------------------------------------------------------------- futures data
export type CandleState = "ok" | "stale" | "missing";

/** One USDT-M perpetual in the futures universe, from the futures data service (never from Spot). */
export interface FuturesContract {
  symbol: string;
  rank: number | null;
  last_price: string | null;
  price_change_pct: string | null;
  quote_volume_24h: string | null;
  spread_bps: string | null;
  mark_price: string | null;
  index_price: string | null;
  basis_bps: string | null;
  funding_rate: string | null;
  next_funding_at: string | null;
  open_interest: string | null;
  open_interest_usdt: string | null;
  metrics_at: string | null;
  candles: Record<string, CandleState>;
  last_15m_at: string | null;
}

export interface FuturesUniverse {
  status: {
    enabled: boolean;
    universe_size: number;
    universe_updated_at: string | null;
    metrics_at: string | null;
    fresh: number;
    stale: string[];
    last_error: string | null;
    last_error_at: string | null;
    paused_until: string | null;
    pending_fetches: number;
  };
  contracts: FuturesContract[];
}

// ------------------------------------------------------------------------------------------- forecasts
export type ForecastHorizon = "1H" | "4H" | "24H" | "3D" | "7D";
export type ForecastDirection = "BULLISH" | "BEARISH" | "NEUTRAL";

/** `validated`: the range comes from a trained model that beat the baseline on unseen data. `edge`: its direction
 *  was proven too; without it `direction` is null and only the range means anything. */
export interface HorizonForecast {
  horizon: ForecastHorizon;
  model: string;
  version: string;
  validated: boolean;
  edge: boolean;
  direction: ForecastDirection | null;
  reference_at: string;
  issued_at: string;
  target_at: string;
  valid_until: string;
  expired: boolean;
  reference_price: string;
  predicted_price: string;
  lower_price: string;
  upper_price: string;
  expected_pct: number;
  lower_pct: number;
  upper_pct: number;
  uncertainty: "low" | "normal" | "high";
  reasons: ForecastEvidence[];
  side: SideCall | null;
}

/** Whether the price ends the horizon higher or lower. `right_pct`: how often answers of this strength were right on
 *  data the model had not seen. `proven`: that was often enough. */
export interface SideCall {
  lean: "up" | "down";
  chance_up_pct: number;
  proven: boolean;
  right_pct: number | null;
  gain_pct: number | null;
  cost_pct: number | null;
  reasons: ForecastEvidence[];
}

export interface ForecastEvidence {
  lean: "up" | "down";
  text: string;
}

/** Trained models: switched on or not, how many are in charge of a horizon, and the last or running training. */
export interface ModelsStatus {
  enabled: boolean;
  active: number;
  error: string | null;
  training: {
    state: "running" | "done" | "failed" | "interrupted";
    stage: string | null;
    started_at: string | null;
    updated_at: string | null;
    finished_at: string | null;
    error: string | null;
  } | null;
}

/** Out-of-sample results of a trained model. Shares are 0 to 1, the rest is in percent. */
export interface ModelValidation {
  passed: boolean;
  direction_passed: boolean;
  reasons: string[];
  direction_reasons: string[];
  forecasts: number;
  times: number;
  test_from: number;
  test_to: number;
  skill_pct: number;
  skill_low_pct: number;
  coverage: number;
  base_coverage: number;
  median_skill_pct: number;
  median_skill_low_pct: number;
  claims: number;
  claim_times: number;
  direction_accuracy: number | null;
  always_one_way: number | null;
}

/** Out-of-sample results of a model that says higher or lower. */
export interface SideValidation {
  passed: boolean;
  reasons: string[];
  cases: number;
  times: number;
  test_from: number;
  test_to: number;
  right: number;
  right_low: number;
  always_one_way: number;
  skill_pct: number;
  gain_pct: number;
  cost_pct: number;
  bands: { low: number; high: number; cases: number; times: number; right: number; gain_pct: number }[];
}

export interface ForecastModelRow {
  key: string;
  version: string;
  market: "spot" | "futures";
  horizon: ForecastHorizon;
  status: "baseline" | "candidate" | "active" | "retired";
  params: Record<string, unknown>;
  data_from: string | null;
  data_to: string | null;
  validation: ModelValidation | SideValidation | null;
  created_at: string;
}

export interface ForecastList {
  market: "spot" | "futures";
  as_of: string;
  status: {
    enabled: boolean;
    models: ModelsStatus;
    last_error: string | null;
    reference_at: string | null;
    waiting: number;
    skipped: Record<string, string>;
  };
  assets: { symbol: string; rank: number | null; held: boolean; regime: string | null; forecasts: HorizonForecast[] }[];
}

export interface PastForecast {
  reference_at: string;
  target_at: string;
  reference_price: string;
  lower_price: string;
  upper_price: string;
  lower_pct: number;
  upper_pct: number;
  actual_price: string | null;
  actual_pct: number | null;
  in_range: boolean | null;
  status: "scored" | "no_data";
}

export interface ForecastDetail {
  symbol: string;
  market: "spot" | "futures";
  regime: string | null;
  forecasts: HorizonForecast[];
  evidence: ForecastEvidence[];
  history_horizon: ForecastHorizon;
  history: PastForecast[];
}

/** Percentages are null until there are enough distinct times to mean something. */
export interface ForecastPerformanceRow {
  horizon: ForecastHorizon;
  model: string;
  version: string;
  status: "baseline" | "candidate" | "active" | "retired";
  regime: string | null;
  scored: number;
  times: number;
  open: number;
  no_data: number;
  enough: boolean;
  coverage_pct: number | null;
  mae_pct: number | null;
  rmse_pct: number | null;
  pinball: number | null;
  skill_pct: number | null;
  directional: number;
  directional_times: number;
  direction_enough: boolean;
  direction_accuracy_pct: number | null;
  always_one_way_pct: number | null;
}

export interface ForecastPerformance {
  market: "spot" | "futures";
  since: string | null;
  min_times: number;
  target_coverage_pct: number;
  rows: ForecastPerformanceRow[];
}

// ---------------------------------------------------------------- opportunities: every setup, refused or not
export type OpportunityState = "waiting" | "open" | "closed" | "missed";

export interface Opportunity {
  id: number;
  market: "spot" | "futures";
  symbol: string;
  side: "long" | "short";
  strategy: string;
  strategy_name: string;
  timeframe: string;
  signal_at: string;
  price: number;
  reasons: { by: string; code: string; text: string; mode: string | null }[];
  /** How it became a signal that was sent: category, engine, paper, user. Empty: it did not. */
  through: string[];
  category: "high" | "opportunity" | "rejected" | null;
  regime_trend: string | null;
  regime_volatility: string | null;
  state: OpportunityState;
  waits_for: string | null;
  entry_price: number | null;
  stop: number | null;
  targets: number[];
  hits: string[];
  ended_at: string | null;
  exit_price: number | null;
  exit_reason: string | null;
  result: number | null;
  result_r: number | null;
}

export interface OpportunityPage {
  items: Opportunity[];
  next: string | null;
}

export interface OpportunityDetail extends Opportunity {
  stages: { stage: string; occurred_at: string; price: number | null }[];
  category_reasons: { code: string; text: string }[];
}

/** Everything but the counts is null until ``enough``. */
export interface OpportunityResults {
  found: number;
  closed: number;
  weeks: number;
  enough: boolean;
  win_rate: number | null;
  mean_r: number | null;
  low_r: number | null;
  high_r: number | null;
  profit_factor: number | null;
  average_pct: number | null;
  fall_r: number | null;
}

export type FilterVerdict = "review" | "keep" | "few";
export type FilterCheck = "trades" | "weeks" | "earned" | "not_worse";

export interface OpportunityFilter {
  by: string;
  by_name: string;
  code: string;
  name: string;
  kind: string;
  refused: number;
  /** Of the opportunities that this filter alone kept back. */
  alone: OpportunityResults;
  verdict: FilterVerdict;
  conditions: { code: FilterCheck; met: boolean | null; have: number | null; need: number | null }[];
}

export interface OpportunityFlow {
  found: number;
  entered: number;
  missed: number;
  running: number;
  closed: number;
  ends: Record<"stop" | "breakeven" | "target" | "time" | "trend" | "gone", number>;
}

export type OpportunityDimension = "strategy" | "side" | "trend" | "volatility" | "timeframe" | "category";

export interface OpportunityEvaluation {
  needs: { shown: number; trades: number; weeks: number };
  verdict: "early" | "fine" | "watch" | "review";
  issued: OpportunityResults;
  refused: OpportunityResults;
  funnel: { issued: OpportunityFlow; refused: OpportunityFlow; by_way: Record<string, number> };
  filters: OpportunityFilter[];
  others: { by: string; by_name: string; code: string; name: string; refused: number }[];
  groups: Record<OpportunityDimension, { value: string; name?: string; issued: OpportunityResults; refused: OpportunityResults }[]>;
  first_at: string | null;
  tracker: { enabled: boolean; running: boolean; looked_until: string | null; failed: number };
  categories: { enabled: boolean; listed: number; complete: number };
}
