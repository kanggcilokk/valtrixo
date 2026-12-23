"use client";

import { useState } from "react";

import { apiSend } from "@/lib/send";
import type { Explanation } from "@/lib/types";

import { useLiveData } from "./LiveData";

function Points({ title, list }: { title: string; list: string[] }) {
  if (!list.length) return null;
  return (
    <div>
      <p className="text-xs font-medium text-muted">{title}</p>
      <ul className="mt-1 list-disc space-y-1 pl-4 marker:text-faint">
        {list.map((x) => (
          <li key={x}>{x}</li>
        ))}
      </ul>
    </div>
  );
}

/**
 * Asks the owner's AI to put one decision of the engine into plain words. It never decides: the server refuses an
 * answer with a number that is not in the engine's data. Shows nothing while no AI key is saved. The button stands in
 * a row of buttons, the answer takes the full width under it.
 */
export function Explain({ subject, label = "Jelaskan pakai AI" }: { subject: string; label?: string }) {
  const { ai } = useLiveData();
  const [state, setState] = useState<{ busy: boolean; error: string | null; answer: Explanation | null }>({ busy: false, error: null, answer: null });
  if (!ai.data?.active_provider) return null;

  async function ask() {
    setState({ busy: true, error: null, answer: null });
    try {
      setState({ busy: false, error: null, answer: await apiSend<Explanation>("POST", "ai/explain", { subject }) });
    } catch (err) {
      setState({ busy: false, error: err instanceof Error ? err.message : "Gangguan jaringan", answer: null });
    }
  }

  const { busy, error, answer } = state;
  return (
    <>
      {answer ? null : (
        <button type="button" onClick={() => void ask()} disabled={busy} className="min-h-9 rounded-sm border border-rule-strong px-3 py-1.5 font-medium text-muted hover:border-paper hover:text-paper disabled:opacity-70">
          {busy ? "AI sedang menulis…" : label}
        </button>
      )}
      <div className="basis-full empty:hidden" aria-live="polite">
        {answer ? (
          <div className="space-y-3 rounded-md border border-rule bg-ground px-4 py-3 [&>*]:max-w-3xl">
            <p>{answer.short}</p>
            <Points title="Kenapa" list={answer.why} />
            <Points title="Yang bisa mengubahnya" list={answer.watch} />
            <p className="text-xs text-faint">
              Ditulis {answer.model} dari data mesin. Angkanya dicek, keputusannya tetap dari mesin.{" "}
              <button type="button" onClick={() => setState({ busy: false, error: null, answer: null })} className="underline decoration-faint underline-offset-4 hover:text-paper">
                Tutup
              </button>
            </p>
          </div>
        ) : null}
        {error ? <p className="max-w-3xl text-brass">{error}</p> : null}
      </div>
    </>
  );
}
