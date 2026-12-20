import type { Metadata } from "next";
import { Suspense } from "react";

import { Loading } from "@/components/States";

import { JournalView } from "./journal-view";

export const metadata: Metadata = { title: "Trading journal" };

export default function JournalPage() {
  return (
    <Suspense fallback={<Loading label="Loading journal" />}>
      <JournalView />
    </Suspense>
  );
}
