"use client";

import { createContext, useContext, type ReactNode } from "react";

import { TIMEFRAMES, type ScannerStatus, type SystemConfig, type TickerList, type Timeframe } from "@/lib/types";
import { useApi, type ApiState } from "@/lib/useApi";

interface LiveData {
  status: ApiState<ScannerStatus>;
  tickers: ApiState<TickerList>;
  config: ApiState<SystemConfig>;
  /** Timeframes enabled on the server, in canonical order (falls back to all until config loads). */
  timeframes: Timeframe[];
}

const Ctx = createContext<LiveData | null>(null);

/** Polls scanner status and the latest scan once for the whole dashboard. */
export function LiveDataProvider({ children }: { children: ReactNode }) {
  const status = useApi<ScannerStatus>("scanner/status", 10_000);
  const tickers = useApi<TickerList>("market/ticker", 15_000);
  const config = useApi<SystemConfig>("system/config");
  const enabled = config.data?.timeframes;
  const timeframes = enabled ? TIMEFRAMES.filter((tf) => enabled.includes(tf)) : TIMEFRAMES;
  return <Ctx.Provider value={{ status, tickers, config, timeframes }}>{children}</Ctx.Provider>;
}

export function useLiveData(): LiveData {
  const value = useContext(Ctx);
  if (!value) throw new Error("useLiveData must be used inside LiveDataProvider");
  return value;
}
