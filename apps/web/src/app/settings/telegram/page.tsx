import type { Metadata } from "next";

import { TelegramView } from "./telegram-view";

export const metadata: Metadata = { title: "Telegram" };

export default function TelegramPage() {
  return <TelegramView />;
}
