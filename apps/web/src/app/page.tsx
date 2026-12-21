import type { Metadata } from "next";

import { SignalsView } from "./signals/signals-view";

export const metadata: Metadata = { title: "Sinyal" };

export default function SignalsPage() {
  return <SignalsView />;
}
