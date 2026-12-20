import type { MetadataRoute } from "next";

/** The installable app (S-16.2): it opens on Scan, so a bill is two taps away. */
export default function manifest(): MetadataRoute.Manifest {
  return {
    id: "/",
    name: "Invoice 360",
    short_name: "Invoice 360",
    description: "Personal spending from your invoices and statements",
    start_url: "/scan",
    scope: "/",
    display: "standalone",
    orientation: "portrait",
    background_color: "#ffffff",
    theme_color: "#171717",
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png", purpose: "any" },
      {
        src: "/icons/icon-maskable-512.png",
        sizes: "512x512",
        type: "image/png",
        purpose: "maskable",
      },
    ],
    shortcuts: [
      {
        name: "Scan a bill",
        short_name: "Scan",
        url: "/scan",
        icons: [{ src: "/icons/icon-192.png", sizes: "192x192", type: "image/png" }],
      },
    ],
  };
}
