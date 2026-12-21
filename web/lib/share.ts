// What the Upload tab says after files were shared into the app (S-16.4). POST /share redirects
// to /upload?shared=<stored>&rejected=<n>, or ?shared=failed when nothing could be taken.

export type ShareNotice = { tone: "ok" | "error"; text: string };

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** The notice for these search params, or null when the page wasn't opened by a share. */
export function shareNotice(params: Pick<URLSearchParams, "get">): ShareNotice | null {
  const shared = params.get("shared");
  if (shared === null) return null;
  if (shared === "failed") {
    return { tone: "error", text: "Couldn't add the shared files. Try again or upload them here." };
  }
  const stored = Number.parseInt(shared, 10);
  const rejected = Number.parseInt(params.get("rejected") ?? "0", 10) || 0;
  if (!Number.isFinite(stored) || stored < 0) return null;
  if (stored === 0) {
    return {
      tone: "error",
      text: "Nothing was added. Share a PDF or an image (jpg, png, webp, heic).",
    };
  }
  const added = `${plural(stored, "shared document", "shared documents")} added.`;
  if (rejected > 0) {
    return {
      tone: "error",
      text: `${added} ${plural(rejected, "file was", "files were")} skipped.`,
    };
  }
  return { tone: "ok", text: added };
}
