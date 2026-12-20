"use client";

import { createContext, useContext, type ReactNode } from "react";

import type { ScannerStatus, TickerList } from "@/lib/types";
import { useApi, type ApiState } from "@/lib/useApi";

interface LiveData {
  status: ApiState<ScannerStatus>;
  tickers: ApiState<TickerList>;
}

const Ctx = createContext<LiveData | null>(null);

/** Polls scanner status and the latest scan once for the whole dashboard. */
export function LiveDataProvider({ children }: { children: ReactNode }) {
  const status = useApi<ScannerStatus>("scanner/status", 10_000);
  const tickers = useApi<TickerList>("market/ticker", 15_000);
  return <Ctx.Provider value={{ status, tickers }}>{children}</Ctx.Provider>;
}

export function useLiveData(): LiveData {
  const value = useContext(Ctx);
  if (!value) throw new Error("useLiveData must be used inside LiveDataProvider");
  return value;
}
