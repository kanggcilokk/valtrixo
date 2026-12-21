import type { Metadata } from "next";
import { Suspense } from "react";

import { Loading } from "@/components/States";

import { JournalView } from "./journal-view";

export const metadata: Metadata = { title: "Jurnal" };

export default function JournalPage() {
  return (
    <Suspense fallback={<Loading label="Memuat jurnal" />}>
      <JournalView />
    </Suspense>
  );
}
