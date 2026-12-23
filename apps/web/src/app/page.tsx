import type { Metadata } from "next";

import { SummaryView } from "./summary/summary-view";

export const metadata: Metadata = { title: "Ringkasan" };

export default function HomePage() {
  return <SummaryView />;
}
