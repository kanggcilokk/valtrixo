import type { Metadata } from "next";
import { Suspense } from "react";

import { Loading } from "@/components/States";

import { PerformanceView } from "./performance-view";

export const metadata: Metadata = { title: "Performa" };

export default function Page() {
  return (
    <Suspense fallback={<Loading label="Memuat" />}>
      <PerformanceView />
    </Suspense>
  );
}
