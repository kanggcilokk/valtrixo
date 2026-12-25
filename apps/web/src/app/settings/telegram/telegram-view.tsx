"use client";

import { useState } from "react";

import { Button, Field, Message } from "@/components/Form";
import { PageHeader } from "@/components/PageHeader";
import { Chip, More, Panel } from "@/components/ui";
import { ErrorNote, Loading } from "@/components/States";
import { apiSend } from "@/lib/send";
import { when } from "@/lib/format";
import { headline, pieces } from "@/lib/telegram";
import type { AlertSettings, NotificationRow } from "@/lib/types";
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
      notify_decisions: a.notify_decisions,
      notify_weekly: a.notify_weekly,
      notify_trial: a.notify_trial,
      notify_high: a.notify_high,
      notify_chance: a.notify_chance,
      notify_watch: a.notify_watch,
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
  const connected = Boolean(a.telegram_configured && a.chat_id);
  const status = !a.telegram_configured ? "Belum terhubung" : !a.chat_id ? "Chat belum ditemukan" : a.enabled ? "Notifikasi aktif" : "Notifikasi mati";

  const steps = (
    <ol className="space-y-6">
      <li className="space-y-3">
        <p className="max-w-3xl">
          <span className="font-semibold">1. Buat bot.</span> Di Telegram, buka <span className="font-medium">@BotFather</span>, kirim <code>/newbot</code> dan ikuti langkahnya. Tempel token yang
          diberikan di sini.
        </p>
        <form
          className="flex flex-wrap items-end gap-3"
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
            className="w-full sm:w-96"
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
      <li className="space-y-3">
        <p className="max-w-3xl">
          <span className="font-semibold">2. Hubungkan chat.</span> Buka bot barumu di Telegram dan kirim pesan apa saja, misalnya <code>/start</code>. Lalu:
        </p>
        <div className="flex flex-wrap items-center gap-3">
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
    </ol>
  );

  return (
    <>
      <Panel title="Bot Telegram" aside={<Chip tone={connected && a.enabled ? "up" : "brass"}>{status}</Chip>}>
        {connected ? (
          <>
            <div className="flex flex-wrap gap-2">
              <Button
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await apiSend("POST", "alerts/telegram/test");
                    return "Pesan tes terkirim. Cek Telegram.";
                  })
                }
              >
                Kirim pesan tes
              </Button>
              <Button
                variant="quiet"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await apiSend("POST", "alerts/telegram/recap");
                    return "Rekap 7 hari terakhir terkirim. Cek Telegram.";
                  })
                }
              >
                Kirim rekap sekarang
              </Button>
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
            </div>
            <More label="Ganti bot atau chat">{steps}</More>
          </>
        ) : (
          steps
        )}
        {msg ? <Message tone={msg.tone}>{msg.text}</Message> : null}
      </Panel>
      <Panel title="Pesan yang dikirim" flush>
        <ul className="divide-y divide-rule">
          {(
            [
              ["enabled", "Semua notifikasi", "Saklar utama"],
              ["notify_signals", "Sinyal baru", "Setiap trade PAPER yang dibuka"],
              ["notify_exits", "Perkembangan sinyal", "Entry, target tercapai, exit dan sinyal batal"],
              ["notify_decisions", "Aset dan posisimu", "Saran JUAL atau TUTUP, dan peringatan kalau data telat"],
              ["notify_weekly", "Rekap mingguan", "Tiap Senin pagi: pasar, hasil PAPER, dan perubahan portfolio"],
              ["notify_trial", "Uji tanpa filter BTC", "Trade yang ditahan filter. Buat dilihat saja, bukan buat diikuti"],
              ["notify_high", "HIGH CONVICTION", "Lolos semua syarat uji histori dan PAPER, juga perkembangannya"],
              ["notify_chance", "OPPORTUNITY", "Pernah untung di kondisi pasar seperti sekarang, tapi belum terbukti"],
              ["notify_watch", "WATCHLIST", "Koin yang tinggal menunggu harga, jam 07:00 dan 19:00 WIB"],
            ] as const
          ).map(([k, label, about]) => (
            <li key={k}>
              <label className="flex cursor-pointer items-center justify-between gap-4 px-4 py-3 hover:bg-raised md:px-5">
                <span>
                  <span className="block font-medium">{label}</span>
                  <span className="block text-xs text-muted">{about}</span>
                </span>
                <input
                  type="checkbox"
                  className="h-5 w-5 shrink-0"
                  checked={a[k]}
                  disabled={busy || !a.telegram_configured}
                  onChange={(e) => void run(async () => (await put({ [k]: e.target.checked }), "Tersimpan."))}
                />
              </label>
            </li>
          ))}
        </ul>
        {a.categories_enabled ? null : (
          <p className="border-t border-rule px-4 py-3 text-xs text-muted md:px-5">
            HIGH CONVICTION, OPPORTUNITY, dan WATCHLIST belum dinyalakan di server, jadi belum ada pesannya. Nyalakan dengan <code>categories.sh on</code> di VPS.
          </p>
        )}
        <p className="border-t border-rule px-4 py-3 text-xs text-faint md:px-5">Strategi yang kamu pantau sendiri punya saklar Telegram masing-masing di Riset › Strategi.</p>
      </Panel>
    </>
  );
}

const STATUS_WORDS: Record<NotificationRow["status"], string> = {
  queued: "menunggu dikirim",
  sent: "terkirim",
  failed: "gagal",
  muted: "tidak dikirim",
};
const STATUS_TONE: Record<NotificationRow["status"], string> = {
  queued: "text-brass",
  sent: "text-muted",
  failed: "text-down",
  muted: "text-faint",
};
/** The message as it looks on Telegram. */
function Body({ text }: { text: string }) {
  return (
    <div className="mt-2 max-w-3xl whitespace-pre-line text-muted">
      {pieces(text).map((p, i) =>
        p.kind === "pre" ? (
          <span key={i} className="my-1 block w-fit max-w-full overflow-x-auto whitespace-pre rounded-sm bg-ground px-3 py-2 font-mono text-xs text-paper">
            {p.text}
          </span>
        ) : p.kind === "code" ? (
          <code key={i}>{p.text}</code>
        ) : (
          <span key={i} className={p.kind === "b" ? "font-semibold text-paper" : p.kind === "i" ? "text-xs text-faint" : ""}>
            {p.text}
          </span>
        ),
      )}
    </div>
  );
}

/** What the decision engine sent, and what it did not send and why. */
function MessageLog() {
  const log = useApi<NotificationRow[]>("notifications?limit=30", 60_000);
  if (!log.data?.length) return null;
  return (
    <Panel title="Pesan terakhir" flush>
      <ul className="divide-y divide-rule">
        {log.data.map((m) => {
          const { first, rest } = headline(m.text);
          return (
            <li key={m.id} className="px-4 py-2.5 md:px-5">
              <details>
                <summary className="flex cursor-pointer flex-wrap items-baseline gap-x-4 gap-y-0.5">
                  <span className="num text-muted">{when(m.created_at)}</span>
                  <span>{first}</span>
                  <span className={`text-xs ${STATUS_TONE[m.status]}`}>
                    {STATUS_WORDS[m.status]}
                    {m.error && m.status !== "sent" ? `: ${m.error}` : ""}
                  </span>
                </summary>
                {rest ? <Body text={rest} /> : null}
              </details>
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

export function TelegramView() {
  const alerts = useApi<AlertSettings>("alerts/settings");
  return (
    <div className="max-w-5xl space-y-5">
      <PageHeader title="Notifikasi Telegram" />
      {alerts.error ? <ErrorNote message={alerts.error} /> : null}
      {alerts.loading && !alerts.data ? <Loading /> : null}
      {alerts.data ? <Telegram a={alerts.data} onSaved={alerts.reload} /> : null}
      <MessageLog />
    </div>
  );
}
