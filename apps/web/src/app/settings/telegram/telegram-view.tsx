"use client";

import { useState } from "react";

import { Button, Field, Message } from "@/components/Form";
import { PageHeader } from "@/components/PageHeader";
import { ErrorNote, Loading } from "@/components/States";
import { apiSend } from "@/lib/send";
import type { AlertSettings } from "@/lib/types";
import { useApi } from "@/lib/useApi";

function Telegram({ a, onSaved }: { a: AlertSettings; onSaved: () => void }) {
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  const run = async (fn: () => Promise<string>) => {
    setBusy(true);
    setMsg(null);
    try {
      setMsg({ tone: "ok", text: await fn() });
      onSaved();
    } catch (err) {
      setMsg({ tone: "error", text: err instanceof Error ? err.message : "Ada yang gagal." });
    } finally {
      setBusy(false);
    }
  };
  const put = (body: Record<string, unknown>) =>
    apiSend<AlertSettings>("PUT", "alerts/telegram", {
      enabled: a.enabled,
      notify_signals: a.notify_signals,
      notify_exits: a.notify_exits,
      ...body,
    });

  if (!a.encryption_ready) {
    return (
      <ErrorNote
        message="Server belum bisa menyimpan token bot."
        hint="Isi AI_KEY_ENCRYPTION_SECRET (minimal 32 karakter) di .env engine lalu restart; installer VPS sudah melakukannya."
      />
    );
  }
  const status = !a.telegram_configured
    ? "Belum terhubung"
    : !a.chat_id
      ? "Token tersimpan, chat belum ditemukan"
      : a.enabled
        ? "Terhubung, notifikasi aktif"
        : "Terhubung, notifikasi mati";
  return (
    <div className="space-y-6">
      <p className={a.enabled && a.chat_id ? "text-up" : "text-muted"}>{status}</p>
      <ol className="max-w-prose list-decimal space-y-6 pl-5">
        <li>
          <p>
            Di Telegram, buka <span className="text-paper">@BotFather</span>, kirim <span className="num">/newbot</span>{" "}
            dan ikuti langkahnya. Tempel token yang diberikan di sini.
          </p>
          <form
            className="mt-2 flex flex-wrap items-end gap-3"
            onSubmit={(e) => {
              e.preventDefault();
              void run(async () => {
                await put({ token: token.trim(), enabled: false });
                setToken("");
                return "Token bot tersimpan (terenkripsi di server). Lanjut ke langkah 2.";
              });
            }}
          >
            <Field
              className="w-full sm:w-80"
              label={a.telegram_configured ? `Token ••••${a.token_hint} tersimpan (tempel untuk ganti)` : "Token bot"}
              type="password"
              autoComplete="off"
              spellCheck={false}
              placeholder="123456789:AA..."
              value={token}
              onChange={(e) => setToken(e.target.value)}
            />
            <Button type="submit" disabled={busy || !token.trim()}>
              Simpan token
            </Button>
          </form>
        </li>
        <li>
          <p>Buka bot barumu di Telegram dan kirim pesan apa saja, misalnya /start. Lalu:</p>
          <div className="mt-2 flex flex-wrap items-center gap-3">
            <Button
              variant="quiet"
              disabled={busy || !a.telegram_configured}
              onClick={() =>
                void run(async () => {
                  const res = await apiSend<AlertSettings>("POST", "alerts/telegram/detect-chat");
                  await put({ enabled: true, chat_id: res.chat_id });
                  return `Terhubung ke ${res.chat_name || "chat kamu"}. Notifikasi aktif.`;
                })
              }
            >
              Cari chat saya
            </Button>
            {a.chat_id ? <span className="num text-muted">Chat {a.chat_id}</span> : null}
          </div>
        </li>
        <li>
          <p>Pilih notifikasi yang mau diterima, lalu kirim pesan tes.</p>
          <div className="mt-2 flex flex-col gap-2">
            {(
              [
                ["enabled", "Kirim notifikasi"],
                ["notify_signals", "Sinyal baru"],
                ["notify_exits", "Entry, target tercapai dan exit"],
              ] as const
            ).map(([k, label]) => (
              <label key={k} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={a[k]}
                  disabled={busy || !a.telegram_configured}
                  onChange={(e) => void run(async () => (await put({ [k]: e.target.checked }), "Tersimpan."))}
                />
                {label}
              </label>
            ))}
          </div>
          <div className="mt-3 flex flex-wrap gap-3">
            <Button
              variant="quiet"
              disabled={busy || !a.chat_id}
              onClick={() =>
                void run(async () => {
                  await apiSend("POST", "alerts/telegram/test");
                  return "Pesan tes terkirim. Cek Telegram.";
                })
              }
            >
              Kirim pesan tes
            </Button>
            {a.telegram_configured ? (
              <Button
                variant="danger"
                disabled={busy}
                onClick={() => {
                  if (!window.confirm("Hapus token bot dan hentikan notifikasi Telegram?")) return;
                  void run(async () => {
                    await apiSend("DELETE", "alerts/telegram");
                    return "Telegram diputus.";
                  });
                }}
              >
                Putuskan
              </Button>
            ) : null}
          </div>
        </li>
      </ol>
      {msg ? <Message tone={msg.tone}>{msg.text}</Message> : null}
      <p className="max-w-prose text-xs text-faint">
        Strategi mana yang boleh kirim notifikasi diatur per strategi di Riset › Strategi (kolom Telegram).
      </p>
    </div>
  );
}

export function TelegramView() {
  const alerts = useApi<AlertSettings>("alerts/settings");
  return (
    <div className="max-w-3xl">
      <PageHeader title="Notifikasi Telegram" />
      {alerts.error ? <ErrorNote message={alerts.error} /> : null}
      {alerts.loading && !alerts.data ? <Loading /> : null}
      {alerts.data ? <Telegram a={alerts.data} onSaved={alerts.reload} /> : null}
    </div>
  );
}
