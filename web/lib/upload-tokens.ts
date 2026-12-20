// Upload tokens for the iOS Shortcut (S-16.4): parsing the API's answers.

export type UploadToken = {
  id: string;
  label: string;
  createdAt: string;
  lastUsedAt: string | null;
};

export type NewUploadToken = UploadToken & { token: string };

export const MAX_LABEL = 100;

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

export function parseToken(raw: unknown): UploadToken {
  const r = (raw ?? {}) as Record<string, unknown>;
  return {
    id: str(r.id),
    label: str(r.label),
    createdAt: str(r.created_at),
    lastUsedAt: typeof r.last_used_at === "string" ? r.last_used_at : null,
  };
}

export function parseTokenList(raw: unknown): UploadToken[] {
  return Array.isArray(raw) ? raw.map(parseToken) : [];
}

export function parseNewToken(raw: unknown): NewUploadToken {
  return { ...parseToken(raw), token: str((raw as Record<string, unknown> | null)?.token) };
}

/** The problem with a name for a new token, or null. */
export function labelProblem(label: string): string | null {
  const trimmed = label.trim();
  if (!trimmed) return "Enter a name, such as the phone's name.";
  if (trimmed.length > MAX_LABEL) return `Use at most ${MAX_LABEL} characters.`;
  return null;
}

/** The address the Shortcut posts to, on this app's own hostname. */
export function shortcutUploadUrl(origin: string): string {
  return `${origin.replace(/\/+$/, "")}/api/upload-token/documents`;
}
