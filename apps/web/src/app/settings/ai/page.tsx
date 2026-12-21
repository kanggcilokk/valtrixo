import type { Metadata } from "next";

import { AISettingsView } from "./ai-settings-view";

export const metadata: Metadata = { title: "Koneksi AI" };

export default function AISettingsPage() {
  return <AISettingsView />;
}
