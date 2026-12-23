"use client";

import Link from "next/link";

import { ago, secondsSince } from "@/lib/format";
import { useNow } from "@/lib/useApi";

import { useLiveData } from "./LiveData";

/** One line: is the market data live, and how old is it. Details live under Pengaturan › Sistem. */
export function StatusStrip() {
  const { status, tickers } = useLiveData();
  const now = useNow(1000);
  const s = status.data;
  const t = tickers.data;
  const current = t?.tickers.filter((x) => x.data_status === "ok").length ?? 0;
  const total = t?.tickers.length ?? 0;
  const scanAge = secondsSince(t?.captured_at, now);
  const clock =
    now === null
      ? ""
      : new Date(now).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit", timeZoneName: "short" });

  let dot = "bg-faint";
  let text = "Memeriksa…";
  if (status.error) {
    dot = "bg-down";
    text = "Server Valtrixo tidak bisa dihubungi";
  } else if (s && (!s.worker_alive || s.observed_state === "stopped" || s.observed_state === "error")) {
    dot = "bg-down";
    text = s.worker_alive ? "Scanner berhenti" : "Worker mati";
  } else if (t && total === 0) {
    dot = "bg-brass";
    text = "Belum ada data pasar";
  } else if (t && (t.is_stale || current < total)) {
    dot = "bg-brass";
    text = t.is_stale ? "Data pasar terlambat" : `Data pasar: ${current} dari ${total} koin terbaru`;
  } else if (t) {
    dot = "bg-up";
    text = "Data pasar live";
  }

  return (
    <header className="flex min-h-12 items-center gap-x-5 border-b border-rule bg-panel px-4 py-2 md:px-8">
      <Link href="/" className="font-[650] md:hidden" style={{ fontStretch: "122%" }}>
        Valtrixo
      </Link>
      <Link href="/settings/system" className="flex min-w-0 items-center gap-2 hover:text-paper" title="Detail di Pengaturan › Sistem">
        <span className={`inline-block h-2 w-2 shrink-0 rounded-full ${dot}`} aria-hidden />
        <span className="truncate">{text}</span>
        {t?.captured_at && !status.error ? <span className="hidden text-faint sm:inline">{ago(scanAge)}</span> : null}
      </Link>
      <span className="num ml-auto shrink-0 text-muted">{clock}</span>
    </header>
  );
}
