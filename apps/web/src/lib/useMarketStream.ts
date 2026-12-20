"use client";

import { useEffect, useRef, useState } from "react";

import type { MarketStreamMessage, Timeframe } from "./types";

export type StreamState = "off" | "connecting" | "live" | "retrying";

/**
 * Live candle updates from the API's /ws/market endpoint. A short-lived ticket is fetched from the
 * dashboard server before every (re)connect. Without NEXT_PUBLIC_VALTRIXO_WS_URL the stream stays off
 * and callers rely on polling.
 */
export function useMarketStream(
  symbol: string | null,
  timeframe: Timeframe,
  onMessage: (msg: MarketStreamMessage) => void,
): StreamState {
  const base = process.env.NEXT_PUBLIC_VALTRIXO_WS_URL?.replace(/\/+$/, "") ?? "";
  const [state, setState] = useState<StreamState>(base && symbol ? "connecting" : "off");
  const handler = useRef(onMessage);

  useEffect(() => {
    handler.current = onMessage;
  }, [onMessage]);

  useEffect(() => {
    if (!base || !symbol) return;
    let socket: WebSocket | null = null;
    let timer: number | undefined;
    let attempt = 0;
    let stopped = false;

    const connect = async () => {
      setState(attempt === 0 ? "connecting" : "retrying");
      let ticket: string | null = null;
      try {
        const res = await fetch("/api/ws-ticket", { method: "POST", cache: "no-store" });
        if (res.ok) ticket = ((await res.json()) as { ticket: string | null }).ticket;
      } catch {
        ticket = null;
      }
      if (stopped) return;
      const query = new URLSearchParams({ symbol, timeframe });
      if (ticket) query.set("ticket", ticket);
      socket = new WebSocket(`${base}/ws/market?${query.toString()}`);
      socket.onopen = () => {
        attempt = 0;
        setState("live");
      };
      socket.onmessage = (event) => {
        try {
          handler.current(JSON.parse(String(event.data)) as MarketStreamMessage);
        } catch {
          // ignore malformed frames
        }
      };
      socket.onclose = () => {
        if (stopped) return;
        attempt += 1;
        setState("retrying");
        const delay = Math.min(30_000, 1000 * 2 ** Math.min(attempt, 5)) + Math.random() * 500;
        timer = window.setTimeout(connect, delay);
      };
    };

    void connect();
    return () => {
      stopped = true;
      if (timer) window.clearTimeout(timer);
      socket?.close();
    };
  }, [base, symbol, timeframe]);

  return base && symbol ? state : "off";
}
