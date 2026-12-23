"use client";

import { useState } from "react";

import { Button, Field, Message } from "@/components/Form";
import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { ErrorNote, Loading } from "@/components/States";
import { apiSend } from "@/lib/send";
import type { AIProvider, AISettings } from "@/lib/types";

export const AI_NAMES: Record<AIProvider, string> = { openai: "OpenAI", anthropic: "Claude (Anthropic)" };
const PLACEHOLDER: Record<AIProvider, string> = { openai: "sk-...", anthropic: "sk-ant-..." };

function ProviderCard({ p, encryptionReady, onSaved }: {
  p: AISettings["providers"][number];
  encryptionReady: boolean;
  onSaved: () => void;
}) {
  const [key, setKey] = useState("");
  const [model, setModel] = useState(p.model ?? p.suggested_models[0] ?? "");
  const [models, setModels] = useState<string[]>(p.suggested_models);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: "ok" | "error"; text: string } | null>(null);

  const save = async () => {
    setMsg(null);
    if (!p.configured && !key.trim()) return setMsg({ tone: "error", text: "Tempel API key dulu." });
    if (!model.trim()) return setMsg({ tone: "error", text: "Pilih model." });
    setBusy(true);
    try {
      await apiSend("PUT", `ai/keys/${p.provider}`, { api_key: key.trim() || null, model: model.trim() });
      setKey("");
      setMsg({ tone: "ok", text: "Tersimpan. Key disimpan terenkripsi di server kamu." });
      onSaved();
    } catch (err) {
      setMsg({ tone: "error", text: err instanceof Error ? err.message : "Gagal menyimpan." });
    } finally {
      setBusy(false);
    }
  };

  const check = async () => {
    setMsg(null);
    setBusy(true);
    try {
      const res = await apiSend<{ models: string[] }>("POST", `ai/keys/${p.provider}/models`);
      setModels(res.models);
      setMsg({ tone: "ok", text: `Key berfungsi. ${res.models.length} model tersedia.` });
    } catch (err) {
      setMsg({ tone: "error", text: err instanceof Error ? err.message : "Pengecekan gagal." });
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!window.confirm(`Hapus key ${AI_NAMES[p.provider]} yang tersimpan di server?`)) return;
    try {
      await apiSend("DELETE", `ai/keys/${p.provider}`);
      onSaved();
    } catch (err) {
      setMsg({ tone: "error", text: err instanceof Error ? err.message : "Gagal menghapus." });
    }
  };

  return (
    <form
      className="space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <div className="flex items-baseline justify-between gap-3 border-b border-rule pb-2">
        <h2 className="heading">{AI_NAMES[p.provider]}</h2>
        <span className={p.configured ? "text-up" : "text-muted"}>
          {p.configured ? `Key ••••${p.key_hint}` : "Belum ada key"}
        </span>
      </div>
      <Field
        label={p.configured ? "Ganti API key (kosongkan kalau tetap)" : "API key"}
        type="password"
        autoComplete="off"
        spellCheck={false}
        placeholder={PLACEHOLDER[p.provider]}
        value={key}
        onChange={(e) => setKey(e.target.value)}
        disabled={!encryptionReady}
      />
      <label className="block">
        <span className="block text-muted">Model</span>
        <input
          list={`models-${p.provider}`}
          value={model}
          onChange={(e) => setModel(e.target.value)}
          className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2.5 py-1.5 outline-none focus:border-paper"
          placeholder={p.provider === "openai" ? "Cek key untuk melihat daftar model" : "claude-sonnet-5-5"}
        />
        <datalist id={`models-${p.provider}`}>
          {models.map((m) => (
            <option key={m} value={m} />
          ))}
        </datalist>
      </label>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy || !encryptionReady}>
          Simpan
        </Button>
        {p.configured ? (
          <>
            <Button variant="quiet" onClick={() => void check()} disabled={busy}>
              Cek key dan daftar model
            </Button>
            <Button variant="danger" onClick={() => void remove()} disabled={busy}>
              Hapus key
            </Button>
          </>
        ) : null}
      </div>
      {msg ? <Message tone={msg.tone}>{msg.text}</Message> : null}
    </form>
  );
}

function Preferences({ s, onSaved }: { s: AISettings; onSaved: () => void }) {
  const [active, setActive] = useState<AIProvider | "">(s.active_provider ?? "");
  const [language, setLanguage] = useState(s.language);
  const [limit, setLimit] = useState(String(s.daily_request_limit));
  const [tokens, setTokens] = useState(String(s.max_output_tokens));
  const [msg, setMsg] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const configured = s.providers.filter((p) => p.configured);

  const save = async () => {
    setMsg(null);
    try {
      await apiSend("PUT", "ai/settings", {
        active_provider: active || null,
        language,
        daily_request_limit: Number(limit),
        max_output_tokens: Number(tokens),
      });
      setMsg({ tone: "ok", text: "Tersimpan." });
      onSaved();
    } catch (err) {
      setMsg({ tone: "error", text: err instanceof Error ? err.message : "Gagal menyimpan." });
    }
  };

  const select = "mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2 py-1.5";
  return (
    <form
      className="space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <h2 className="heading border-b border-rule pb-2">Preferensi</h2>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block">
          <span className="block text-muted">AI utama</span>
          <select value={active} onChange={(e) => setActive(e.target.value as AIProvider | "")} className={select}>
            <option value="">Tidak ada</option>
            {configured.map((p) => (
              <option key={p.provider} value={p.provider}>
                {AI_NAMES[p.provider]}
              </option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="block text-muted">Bahasa jawaban</span>
          <select value={language} onChange={(e) => setLanguage(e.target.value as "id" | "en")} className={select}>
            <option value="id">Bahasa Indonesia</option>
            <option value="en">English</option>
          </select>
        </label>
        <Field
          label="Request per hari"
          inputMode="numeric"
          value={limit}
          onChange={(e) => setLimit(e.target.value)}
          hint={`${s.used_today} terpakai hari ini. Tiap request ditagih ke akun AI kamu.`}
        />
        <Field
          label="Batas panjang jawaban"
          inputMode="numeric"
          value={tokens}
          suffix="token"
          onChange={(e) => setTokens(e.target.value)}
          hint="Model reasoning butuh ruang untuk berpikir; 4000 aman untuk mulai."
        />
      </div>
      <Button type="submit">Simpan preferensi</Button>
      {msg ? <Message tone={msg.tone}>{msg.text}</Message> : null}
    </form>
  );
}

export function AISettingsView() {
  const settings = useLiveData().ai; // shared, so the Jelaskan buttons appear as soon as a key is saved
  const s = settings.data;
  return (
    <div className="max-w-3xl space-y-10">
      <PageHeader title="Koneksi AI">
        <span>Key OpenAI atau Claude milikmu sendiri, untuk tombol Jelaskan, AI analyst dan pendapat AI di sinyal.</span>
      </PageHeader>
      {settings.error ? <ErrorNote message={settings.error} /> : null}
      {settings.loading && !s ? <Loading /> : null}
      {s ? (
        <>
          {!s.encryption_ready ? (
            <Message tone="warn">
              Isi <code>AI_KEY_ENCRYPTION_SECRET</code> (32+ karakter acak) di environment API lalu restart. Key
              disimpan terenkripsi dengan itu.
            </Message>
          ) : (
            <p className="text-muted">
              Key dienkripsi di server kamu dan tidak pernah dikirim balik ke browser. Biaya pemakaian ditagih ke akun
              AI kamu; batas harian di bawah membatasinya. Tombol Jelaskan cuma mengirim saran mesin, harga dan
              persentase. Jumlah koin dan saldomu tidak ikut dikirim.
            </p>
          )}
          {s.providers.map((p) => (
            <ProviderCard
              key={`${p.provider}-${p.updated_at ?? "none"}`}
              p={p}
              encryptionReady={s.encryption_ready}
              onSaved={settings.reload}
            />
          ))}
          <Preferences
            key={`${s.active_provider}-${s.language}-${s.daily_request_limit}-${s.max_output_tokens}`}
            s={s}
            onSaved={settings.reload}
          />
        </>
      ) : null}
    </div>
  );
}
