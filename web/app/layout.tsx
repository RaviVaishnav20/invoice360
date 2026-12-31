import type { Metadata, Viewport } from "next";
import { Geist, Geist_Mono } from "next/font/google";

import { ServiceWorker } from "@/components/shell/service-worker";

import "./globals.css";

const geistSans = Geist({
  variable: "--font-geist-sans",
  subsets: ["latin"],
});

const geistMono = Geist_Mono({
  variable: "--font-geist-mono",
  subsets: ["latin"],
});

export const metadata: Metadata = {
  title: "Invoice 360",
  description: "Personal spending from your invoices and statements",
  // Installed on an iPhone home screen (S-16.2): full screen, with its own name and icon.
  appleWebApp: { capable: true, title: "Invoice 360", statusBarStyle: "default" },
  icons: { apple: "/icons/apple-touch-icon.png" },
};

export const viewport: Viewport = {
  themeColor: "#171717",
  viewportFit: "cover",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="en" className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}>
      {/* Browser extensions (e.g. ColorZilla) add attributes to <body> before React loads.
          This ignores attribute differences on <body> only, not on anything inside it. */}
      <body className="min-h-full flex flex-col" suppressHydrationWarning>
        {/* The soft light behind every page (S-35.5): fixed, under everything, takes no clicks. */}
        <div aria-hidden className="ambient-light" data-testid="ambient-light" />
        {children}
        <ServiceWorker />
      </body>
    </html>
  );
}
