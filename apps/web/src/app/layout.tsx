import "@fontsource-variable/archivo/wdth.css";
import "./globals.css";

import type { Metadata } from "next";

import { LiveDataProvider } from "@/components/LiveData";
import { BottomBar, Rail, SubNav } from "@/components/Rail";
import { StatusStrip } from "@/components/StatusStrip";

export const metadata: Metadata = {
  title: { default: "Valtrixo", template: "%s | Valtrixo" },
  description: "Sinyal trading crypto yang bisa dijelaskan. Eksekusi tetap manual.",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="id">
      <body className="min-h-screen">
        <LiveDataProvider>
          <div className="flex min-h-screen flex-col md:flex-row">
            <Rail />
            <div className="flex min-w-0 flex-1 flex-col">
              <StatusStrip />
              <SubNav />
              <main className="w-full min-w-0 max-w-7xl flex-1 px-4 pb-28 pt-5 md:px-8 md:pb-12 md:pt-7">{children}</main>
            </div>
          </div>
          <BottomBar />
        </LiveDataProvider>
      </body>
    </html>
  );
}
