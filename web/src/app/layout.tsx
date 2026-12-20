import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "MacroFlow Copilot — 无技术分析宏观与机构流指挥舱",
  description:
    "Strictly read-only macro plumbing, term premium, offshore dollar basis, dual-track criticality (BSADF/LPPLS), and systematic deleveraging cockpit. Zero execution, zero TA.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="zh-CN" className="dark">
      <body className="min-h-screen bg-terminal-bg text-slate-100 antialiased">
        {children}
      </body>
    </html>
  );
}
