import type { Metadata } from "next";

import { RiskSettingsView } from "./risk-settings";

export const metadata: Metadata = { title: "Modal & risiko" };

export default function SettingsPage() {
  return <RiskSettingsView />;
}
