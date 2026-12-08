import { withBasePath } from "../src/base-path";
import type { Metadata } from "next";
import localFont from "next/font/local";
import type { ReactNode } from "react";
import { AuthProvider } from "../src/auth/context";
import "./globals.css";

const sans = localFont({
  src: [
    {
      path: "../public/fonts/ibm-plex-sans-latin-400-normal.woff2",
      weight: "400",
    },
    {
      path: "../public/fonts/ibm-plex-sans-latin-500-normal.woff2",
      weight: "500",
    },
    {
      path: "../public/fonts/ibm-plex-sans-latin-600-normal.woff2",
      weight: "600",
    },
  ],
  variable: "--plex-sans",
  display: "swap",
});
const mono = localFont({
  src: "../public/fonts/ibm-plex-mono-latin-400-normal.woff2",
  variable: "--plex-mono",
  display: "swap",
  preload: false,
});
const serif = localFont({
  src: "../public/fonts/source-serif-4-latin-600-normal.woff2",
  weight: "600",
  variable: "--source-serif",
  display: "swap",
});

export const metadata: Metadata = {
  title: "Markweave",
  description: "Markdown document conversion",
  icons: {
    icon: { url: withBasePath("/markweave-icon.svg"), type: "image/svg+xml" },
  },
};
export const dynamic = "force-dynamic";

export default function RootLayout({
  children,
}: Readonly<{ children: ReactNode }>) {
  return (
    <html
      className={`${sans.variable} ${mono.variable} ${serif.variable}`}
      lang="en"
    >
      <body>
        <AuthProvider>{children}</AuthProvider>
      </body>
    </html>
  );
}
