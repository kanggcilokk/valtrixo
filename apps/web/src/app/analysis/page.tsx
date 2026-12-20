import type { Metadata } from "next";
import { Suspense } from "react";

import { Loading } from "@/components/States";

import { AnalysisView } from "./analysis-view";

export const metadata: Metadata = { title: "Asset analysis" };

export default function AnalysisPage() {
  return (
    <Suspense fallback={<Loading label="Loading chart" />}>
      <AnalysisView />
    </Suspense>
  );
}
