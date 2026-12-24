// The app's menu: the pages for trading, and two groups that open with tabs, Riset and Pengaturan. The sidebar (laptop),
// and on a phone the bottom bar, the page behind "Lainnya" and the tabs all read this.

export interface NavItem {
  href: string;
  label: string;
  /** What it is for, on the page behind "Lainnya". */
  about: string;
}

export interface NavGroup {
  key: "trading" | "riset" | "pengaturan";
  label: string;
  items: NavItem[];
}

export const GROUPS: NavGroup[] = [
  {
    key: "trading",
    label: "Trading",
    items: [
      { href: "/", label: "Ringkasan", about: "Yang perlu dilakukan sekarang" },
      { href: "/signals", label: "Sinyal", about: "Trade PAPER dan hasilnya" },
      { href: "/portfolio", label: "Portfolio", about: "Koin Spot dan transaksimu" },
      { href: "/journal", label: "Jurnal", about: "Posisi futures dan hasilnya" },
    ],
  },
  {
    // the most useful first; what has never shown a profit last
    key: "riset",
    label: "Riset",
    items: [
      { href: "/scanner", label: "Scanner", about: "Harga dan volume semua koin" },
      { href: "/analysis", label: "Analisis koin", about: "Chart satu koin" },
      { href: "/forecast", label: "Forecast", about: "Rentang harga yang wajar" },
      { href: "/risk", label: "Kalkulator posisi", about: "Berapa yang dibeli supaya rugi tetap kecil" },
      { href: "/performance", label: "Performa", about: "Rapor semua mode dan forecast" },
      { href: "/backtesting", label: "Backtest", about: "Uji strategi satuan di data lama" },
      { href: "/strategy-lab", label: "Strategi", about: "Strategi satuan, belum ada yang terbukti untung" },
      { href: "/ai", label: "AI analyst", about: "Eksperimen lama, jangan buat trading" },
    ],
  },
  {
    key: "pengaturan",
    label: "Pengaturan",
    items: [
      { href: "/settings", label: "Modal & risiko", about: "Modal, risiko per trade, biaya" },
      { href: "/settings/telegram", label: "Telegram", about: "Bot dan jenis pesan" },
      { href: "/settings/ai", label: "AI", about: "Key OpenAI atau Claude" },
      { href: "/settings/system", label: "Sistem", about: "Server, penjaga, backup, data" },
    ],
  },
];

/** What a phone keeps under the thumb: the pages for every day. The rest is one tap further. */
export const DAILY = ["/", "/signals", "/portfolio", "/journal"];
export const MENU = "/menu";

/** "/" and "/settings" only match themselves; other items also match their sub-paths. */
export function isActive(href: string, pathname: string): boolean {
  if (href === "/" || href === "/settings") return pathname === href;
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function groupOf(pathname: string): NavGroup {
  return GROUPS.find((g) => g.items.some((i) => isActive(i.href, pathname))) ?? GROUPS[0];
}
