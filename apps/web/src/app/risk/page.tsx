import type { Metadata } from "next";

import { RiskView } from "./risk-view";

export const metadata: Metadata = { title: "Kalkulator posisi" };

export default function RiskPage() {
  return <RiskView />;
}
