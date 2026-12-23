// The app's menu: four groups. The sidebar (laptop) and the bottom bar plus sub-tabs (phone) both read this.

export interface NavItem {
  href: string;
  label: string;
}

export interface NavGroup {
  key: "trading" | "riset" | "pasar" | "pengaturan";
  label: string;
  items: NavItem[];
}

export const GROUPS: NavGroup[] = [
  {
    key: "trading",
    label: "Trading",
    items: [
      { href: "/", label: "Ringkasan" },
      { href: "/signals", label: "Sinyal" },
      { href: "/portfolio", label: "Portfolio" },
      { href: "/journal", label: "Jurnal" },
      { href: "/risk", label: "Kalkulator posisi" },
    ],
  },
  {
    key: "riset",
    label: "Riset",
    items: [
      { href: "/backtesting", label: "Backtest" },
      { href: "/strategy-lab", label: "Strategi" },
      { href: "/performance", label: "Performa" },
    ],
  },
  {
    key: "pasar",
    label: "Pasar",
    items: [
      { href: "/scanner", label: "Scanner" },
      { href: "/forecast", label: "Forecast" },
      { href: "/analysis", label: "Analisis koin" },
      { href: "/ai", label: "AI analyst" },
    ],
  },
  {
    key: "pengaturan",
    label: "Pengaturan",
    items: [
      { href: "/settings", label: "Modal & risiko" },
      { href: "/settings/telegram", label: "Telegram" },
      { href: "/settings/ai", label: "AI" },
      { href: "/settings/system", label: "Sistem" },
    ],
  },
];

/** "/" and "/settings" only match themselves; other items also match their sub-paths. */
export function isActive(href: string, pathname: string): boolean {
  if (href === "/" || href === "/settings") return pathname === href;
  return pathname === href || pathname.startsWith(`${href}/`);
}

export function groupOf(pathname: string): NavGroup {
  return GROUPS.find((g) => g.items.some((i) => isActive(i.href, pathname))) ?? GROUPS[0];
}
