/**
 * Hostnames the Next.js dev server also serves its scripts and live reload to (S-16.1).
 *
 * In development Next.js blocks requests for its own assets from any host but localhost, so a
 * phone opening the HTTPS hostname would get a page that never loads. The hostname comes from
 * APP_BASE_URL, the same value Caddy serves.
 */
export function devOrigins(baseUrl: string | undefined): string[] {
  if (!baseUrl) return [];
  let hostname: string;
  try {
    hostname = new URL(baseUrl).hostname;
  } catch {
    return [];
  }
  if (!hostname || hostname === "localhost" || hostname === "127.0.0.1") return [];
  return [hostname];
}
