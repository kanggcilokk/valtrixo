"use client";

import { useState } from "react";

import { Button, Field, isDecimal, Message } from "@/components/Form";
import { PageHeader } from "@/components/PageHeader";
import { Panel } from "@/components/ui";
import { ErrorNote, Loading } from "@/components/States";
import { apiSend } from "@/lib/send";
import type { RiskSettings, RiskSettingsInput } from "@/lib/types";
import { useApi } from "@/lib/useApi";

import { RiskEnginePanel, useRiskEngine } from "./risk-engine";

interface LimitField {
  key: keyof RiskSettingsInput;
  label: string;
  suffix?: string;
  hint?: string;
  int?: boolean;
}

const GROUPS: { title: string; note?: string; fields: LimitField[] }[] = [
  {
    title: "Modal dan risiko",
    fields: [
      { key: "trading_capital", label: "Modal trading", suffix: "USDT", hint: "Uang yang siap kamu pakai untuk trading" },
      { key: "risk_per_trade_pct", label: "Risiko per trade", suffix: "%", hint: "Rugi kalau kena stop loss. Saran: 1%" },
      { key: "max_open_positions", label: "Maksimal posisi terbuka", int: true },
      { key: "daily_loss_limit_pct", label: "Batas rugi harian", suffix: "%", hint: "Reset jam 07.00 WIB (00.00 UTC)" },
      { key: "min_risk_reward", label: "Minimal reward per 1 risiko", suffix: "R", hint: "2 berarti risk/reward 1:2" },
      { key: "max_portfolio_exposure_pct", label: "Maksimal eksposur portofolio", suffix: "%", hint: "Total nilai posisi dibanding modal" },
      { key: "consecutive_loss_warning", label: "Peringatan setelah kalah beruntun", int: true },
    ],
  },
  {
    title: "Biaya Spot",
    fields: [
      { key: "fee_rate_pct", label: "Fee per sisi", suffix: "%", hint: "Cek tier fee Binance kamu" },
      { key: "slippage_bps", label: "Perkiraan slippage per order", suffix: "bps", hint: "1 bps = 0,01%" },
    ],
  },
  {
    title: "Futures",
    note: "Dipakai untuk sinyal, kalkulator dan backtest di market Futures (USDT-M).",
    fields: [
      { key: "max_leverage", label: "Leverage maksimal", suffix: "x", int: true, hint: "App tidak akan menyarankan lebih dari ini" },
      { key: "futures_fee_rate_pct", label: "Taker fee", suffix: "%", hint: "Market order dan stop; 0,05% untuk user biasa" },
      { key: "futures_maker_fee_pct", label: "Maker fee", suffix: "%", hint: "Limit order take profit; 0,02% untuk user biasa" },
      { key: "maintenance_margin_pct", label: "Maintenance margin", suffix: "%", hint: "Untuk perkiraan likuidasi; koin kecil lebih tinggi" },
    ],
  },
];
const FIELDS = GROUPS.flatMap((g) => g.fields);

function trim(v: string): string {
  return v.includes(".") ? v.replace(/0+$/, "").replace(/\.$/, "") : v;
}

/** What the server holds, as it stands in the fields. */
const inFields = (settings: RiskSettings): Record<string, string> => Object.fromEntries(FIELDS.map((f) => [f.key, trim(String(settings[f.key]))]));

function LimitsForm({ settings, onSaved }: { settings: RiskSettings; onSaved: () => void }) {
  const [form, setForm] = useState(() => inFields(settings));
  const [state, setState] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [saving, setSaving] = useState(false);

  const save = async () => {
    const bad = FIELDS.find((f) => !(f.int ? /^\d+$/.test(form[f.key]) : isDecimal(form[f.key])));
    if (bad) {
      setState({ tone: "error", text: `${bad.label}: isi dengan angka.` });
      return;
    }
    setSaving(true);
    try {
      const body = Object.fromEntries(FIELDS.map((f) => [f.key, f.int ? Number(form[f.key]) : form[f.key]]));
      setForm(inFields(await apiSend<RiskSettings>("PUT", "settings/risk", body)));
      setState({ tone: "ok", text: "Tersimpan." });
      onSaved();
    } catch (err) {
      setState({ tone: "error", text: err instanceof Error ? err.message : "Gagal menyimpan." });
    } finally {
      setSaving(false);
    }
  };

  return (
    <form
      className="space-y-5"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      {GROUPS.map((g) => (
        <Panel key={g.title} title={g.title}>
          {g.note ? <p className="text-muted">{g.note}</p> : null}
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {g.fields.map((f) => (
              <Field
                key={f.key}
                label={f.label}
                suffix={f.suffix}
                hint={f.hint}
                inputMode={f.int ? "numeric" : "decimal"}
                value={form[f.key]}
                onChange={(e) => setForm((s) => ({ ...s, [f.key]: e.target.value }))}
              />
            ))}
          </div>
        </Panel>
      ))}
      <div className="flex flex-wrap items-center gap-4">
        <Button type="submit" disabled={saving}>
          {saving ? "Menyimpan…" : "Simpan"}
        </Button>
        {state ? <Message tone={state.tone}>{state.text}</Message> : null}
      </div>
    </form>
  );
}

export function RiskSettingsView() {
  const settings = useApi<RiskSettings>("settings/risk");
  const engine = useRiskEngine();
  return (
    <div className="max-w-5xl space-y-5">
      <PageHeader title="Modal & risiko" lead="Dipakai oleh sinyal, kalkulator posisi dan jurnal." />
      {settings.error ? <ErrorNote message={settings.error} /> : null}
      {settings.loading && !settings.data ? <Loading /> : null}
      {settings.data ? (
        <LimitsForm
          settings={settings.data}
          onSaved={() => {
            settings.reload();
            engine.reload();
          }}
        />
      ) : null}
      <RiskEnginePanel data={engine.data} error={engine.error} loading={engine.loading} />
    </div>
  );
}
