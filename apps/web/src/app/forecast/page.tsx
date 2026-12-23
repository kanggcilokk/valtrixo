import type { Metadata } from "next";
import { Suspense } from "react";

import { Loading } from "@/components/States";

import { ForecastView } from "./forecast-view";

export const metadata: Metadata = { title: "Forecast" };

export default function Page() {
  return (
    <Suspense fallback={<Loading label="Memuat" />}>
      <ForecastView />
    </Suspense>
  );
}
