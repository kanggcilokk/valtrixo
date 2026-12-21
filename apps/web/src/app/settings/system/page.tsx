import type { Metadata } from "next";

import { SystemView } from "./system-view";

export const metadata: Metadata = { title: "Sistem" };

export default function SystemPage() {
  return <SystemView />;
}
