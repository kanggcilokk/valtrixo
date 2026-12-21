import type { Metadata } from "next";
import { Suspense } from "react";

import { Loading } from "@/components/States";

import { PortfolioView } from "./portfolio-view";

export const metadata: Metadata = { title: "Portfolio" };

export default function PortfolioPage() {
  return (
    <Suspense fallback={<Loading label="Memuat portfolio" />}>
      <PortfolioView />
    </Suspense>
  );
}
