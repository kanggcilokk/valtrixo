import type { Metadata } from "next";
import { Suspense } from "react";

import { Loading } from "@/components/States";

import { SignalsView } from "./signals-view";

export const metadata: Metadata = { title: "Sinyal" };

export default function SignalsPage() {
  return (
    <Suspense fallback={<Loading label="Memuat" />}>
      <SignalsView />
    </Suspense>
  );
}
