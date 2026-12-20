import "@fontsource-variable/archivo/wdth.css";
import "./globals.css";

import type { Metadata } from "next";

import { LiveDataProvider } from "@/components/LiveData";
import { Rail } from "@/components/Rail";
import { StatusStrip } from "@/components/StatusStrip";

export const metadata: Metadata = {
  title: { default: "Valtrixo", template: "%s | Valtrixo" },
  description: "Crypto market scanning and explainable signal analysis. Manual execution only.",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className="min-h-screen">
        <LiveDataProvider>
          <div className="flex min-h-screen flex-col md:flex-row">
            <Rail />
            <div className="flex min-w-0 flex-1 flex-col">
              <StatusStrip />
              <main className="min-w-0 flex-1 px-5 py-7 md:px-8">{children}</main>
            </div>
          </div>
        </LiveDataProvider>
      </body>
    </html>
  );
}
