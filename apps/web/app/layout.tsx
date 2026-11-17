import type { Metadata } from "next";
import { Fraunces, Inter } from "next/font/google";
import "@fontsource-variable/jetbrains-mono/wght.css";
import "./globals.css";
import { SiteShell } from "@/components/layout/site-shell";
import { THEME_BOOTSTRAP } from "@/lib/theme";

// Fraunces for display: a warm serif with real italics, which is what stops the
// headings reading like every other dark-mode developer tool. Inter carries the
// interface copy, JetBrains Mono the sequence data and labels. All self-hosted
// in the build output, so the browser never needs a font-CDN request. Mono is
// bundled from Fontsource because Google's current URLs break Next 15's loader.
const display = Fraunces({
  subsets: ["latin"],
  variable: "--font-display",
  display: "swap",
});

const sans = Inter({
  subsets: ["latin"],
  variable: "--font-sans",
  display: "swap",
});

export const metadata: Metadata = {
  title: "CasAI — Provenance Lab",
  description:
    "The system of record for gene editing. Track CRISPR and base-editing computational runs with full provenance.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="en"
      className={`${display.variable} ${sans.variable}`}
      suppressHydrationWarning
    >
      <body>
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOTSTRAP }} />
        <a href="#main-content" className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:bg-bg-card focus:p-3">Skip to content</a>
        <SiteShell>{children}</SiteShell>
      </body>
    </html>
  );
}
