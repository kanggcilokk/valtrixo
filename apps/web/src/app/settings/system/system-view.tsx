"use client";

import { IntegrityMatrix } from "@/components/IntegrityMatrix";
import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { More, Panel, Rows } from "@/components/ui";
import { ErrorNote } from "@/components/States";
import { ago, secondsSince, when } from "@/lib/format";
import type { GuardState, ScannerRun } from "@/lib/types";
import { useApi, useNow } from "@/lib/useApi";

const STATES: Record<string, string> = {
  starting: "Mulai",
  running: "Berjalan",
  degraded: "Berjalan, sebagian data bermasalah",
  stopped: "Berhenti",
  error: "Error",
};
const RUN_STATUS: Record<ScannerRun["status"], string> = {
  running: "berjalan",
  completed: "selesai",
  partial: "sebagian",
  failed: "gagal",
};
const COUNTERS: { key: string; label: string; help: string }[] = [
  { key: "closed_1m", label: "Candle 1m diterima", help: "Candle live yang diterima dari stream Binance" },
  { key: "duplicates", label: "Duplikat diabaikan", help: "Candle yang sudah diproses, dibuang tanpa efek" },
  { key: "rejected", label: "Candle ditolak", help: "Gagal validasi (urutan OHLC, waktu, volume)" },
  { key: "gaps_detected", label: "Celah terdeteksi", help: "Menit yang terlewat di stream live" },
  { key: "gap_minutes_filled", label: "Menit dipulihkan", help: "Menit yang terlewat, diambil ulang dari Binance" },
  { key: "gap_minutes_unavailable", label: "Menit tanpa data di Binance", help: "Celah dari sisi exchange, dicatat apa adanya" },
  { key: "reconciled", label: "Candle timeframe besar dicek", help: "Candle buatan lokal dibandingkan dengan milik Binance" },
  { key: "reconcile_mismatches", label: "Selisih diperbaiki", help: "Diganti dengan kline Binance" },
];

/** Whether anyone is told when Valtrixo stops, and whether the data survives the loss of this server. */
function Guard() {
  const { data: g, error } = useApi<GuardState>("guard", 60_000);
  const now = useNow(30_000);
  if (error) return <ErrorNote message={error} />;
  if (!g) return null;
  const b = g.backup;
  const rows: [string, React.ReactNode, string?][] = [
    [
      "Pengecekan tiap 5 menit",
      g.active ? `Aktif, terakhir ${ago(secondsSince(g.checked_at!, now))}` : g.checked_at ? `Berhenti sejak ${when(g.checked_at)}` : "Belum pernah jalan",
      g.active ? "text-up" : "text-down",
    ],
    ["Kabar kalau VPS mati", g.outside_error ? `Gagal: ${g.outside_error}` : g.outside ? "Aktif" : "Belum diaktifkan", g.outside_error ? "text-down" : g.outside ? "text-up" : "text-brass"],
    ["Backup harian", b.at ? `${when(b.at)}${b.bytes ? `, ${(b.bytes / 1e6).toFixed(1)} MB` : ""}` : "Belum tercatat, dibuat sekali sehari", b.at ? undefined : "text-muted"],
    [
      "Salinan di Telegram",
      b.copy_error ? `Gagal: ${b.copy_error}` : b.copies ? (b.copy_at ? `Terkirim ${when(b.copy_at)}` : "Aktif, belum ada yang terkirim") : "Belum diaktifkan",
      b.copy_error ? "text-down" : b.copies ? "text-up" : "text-brass",
    ],
  ];
  return (
    <Panel title="Penjaga dan backup" flush>
      {g.problems.length ? (
        <ul className="space-y-1 border-b border-rule bg-down/10 px-4 py-3 md:px-5">
          {g.problems.map((p) => (
            <li key={p.code}>
              {p.text} <span className="num text-muted">Sejak {when(p.since)}.</span>
            </li>
          ))}
        </ul>
      ) : null}
      <Rows items={rows} />
    </Panel>
  );
}

export function SystemView() {
  const { status, tickers, timeframes } = useLiveData();
  const runs = useApi<ScannerRun[]>("scanner/runs?limit=8", 30_000);
  const now = useNow(5000);
  const s = status.data;
  const counters = s?.details.counters ?? {};
  const list = tickers.data?.tickers ?? [];

  const rows: [string, React.ReactNode, string?][] = [
    ["Scanner", s ? (s.worker_alive ? STATES[s.observed_state] ?? s.observed_state : "Worker mati") : "—", s && !s.worker_alive ? "text-down" : undefined],
    ["Detak terakhir worker", ago(s?.heartbeat_age_seconds), s && !s.worker_alive ? "text-down" : undefined],
    ["Koin dipantau", s ? String(s.universe_size) : "—"],
    ["Scan terakhir", s?.last_run ? `${s.last_run.assets_ok} dari ${s.last_run.assets_scanned} koin datanya terbaru, ${ago(secondsSince(s.last_run.started_at, now))}` : "—"],
    ["Stream Binance", s?.details.ws_connections ? `${s.details.ws_connected ?? 0} dari ${s.details.ws_connections} tersambung` : "Mati"],
    ["Pemakaian limit API Binance", s?.details.weight_budget_1m ? `${s.details.weight_used_1m ?? 0} / ${s.details.weight_budget_1m} per menit` : "—"],
    ["Error terakhir", s?.last_error ?? "Tidak ada", s?.last_error ? "text-down" : "text-muted"],
  ];

  return (
    <div className="space-y-5">
      <PageHeader title="Sistem" lead="Kondisi server dan data pasar. Biasanya tidak perlu dibuka: penjaga mengabari lewat Telegram kalau ada yang macet." />
      {status.error ? <ErrorNote message={status.error} hint="Dashboard membaca VALTRIXO_API_URL dan VALTRIXO_API_READ_TOKEN di server." /> : null}

      <div className="grid items-start gap-5 xl:grid-cols-2">
        <Panel
          title="Scanner"
          flush
          help={
            <p>
              Menyalakan atau mematikan scanner butuh token admin, yang tidak dipegang dashboard: <code>POST /api/scanner/start</code> atau <code>/stop</code> dengan{" "}
              <code>Authorization: Bearer $API_ADMIN_TOKEN</code>.
            </p>
          }
        >
          <Rows items={rows} />
        </Panel>
        <Guard />
      </div>

      {list.length ? <IntegrityMatrix tickers={list} timeframes={timeframes} /> : null}

      <Panel title="Scan terakhir" flush={Boolean(runs.data?.length)}>
        {runs.data && runs.data.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="grid-table stack">
              <thead>
                <tr>
                  <th>Mulai</th>
                  <th>Status</th>
                  <th className="r">Discan</th>
                  <th className="r">Terbaru</th>
                  <th className="r">Bermasalah</th>
                  <th>Catatan</th>
                </tr>
              </thead>
              <tbody>
                {runs.data.map((r) => (
                  <tr key={r.id}>
                    <td className="num">{ago(secondsSince(r.started_at, now))}</td>
                    <td data-label="Status" className={r.status === "completed" ? "" : "text-brass"}>
                      {RUN_STATUS[r.status] ?? r.status}
                    </td>
                    <td data-label="Discan" className="r num">
                      {r.assets_scanned}
                    </td>
                    <td data-label="Terbaru" className="r num">
                      {r.assets_ok}
                    </td>
                    <td data-label="Bermasalah" className={`r num ${r.assets_degraded ? "text-brass" : "text-muted"}`}>
                      {r.assets_degraded}
                    </td>
                    <td data-label="Catatan" className="max-w-md truncate text-muted">
                      {r.error ?? "—"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="text-muted">{runs.error ?? "Belum ada scan yang tercatat."}</p>
        )}
      </Panel>

      <More label="Hitungan integritas data sejak worker jalan">
        <Panel flush>
          <Rows
            items={COUNTERS.map((c) => [
              <span key={c.key}>
                <span className="block text-paper">{c.label}</span>
                <span className="block text-xs">{c.help}</span>
              </span>,
              counters[c.key] ?? "—",
            ])}
          />
        </Panel>
      </More>
    </div>
  );
}
