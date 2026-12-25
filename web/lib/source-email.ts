// The email a document was imported from (S-32.1, S-34.2): its sender, subject and date, and the
// Gmail account it came through. Never the email's body. The API leaves these out in "view as".

export type SourceEmail = {
  fromName: string | null;
  fromEmail: string | null;
  subject: string | null;
  sentAt: string | null;
};

/** A document's origin: the email and Gmail account; both null for an upload. */
export type DocumentSource = {
  sourceEmail: SourceEmail | null;
  gmailAccount: string | null;
};

const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};

/** The `source_email` of an API body, or null when it is missing or empty. */
export function parseSourceEmail(value: unknown): SourceEmail | null {
  if (value === null || typeof value !== "object") return null;
  const r = record(value);
  const email: SourceEmail = {
    fromName: text(r.from_name),
    fromEmail: text(r.from_email),
    subject: text(r.subject),
    sentAt: text(r.sent_at),
  };
  return email.fromName || email.fromEmail || email.subject || email.sentAt ? email : null;
}

/** `source_email` and `gmail_account` of a document in an API body. */
export function parseDocumentSource(body: unknown): DocumentSource {
  const d = record(body);
  const sourceEmail = parseSourceEmail(d.source_email);
  return { sourceEmail, gmailAccount: sourceEmail ? text(d.gmail_account) : null };
}

/** "Amazon.ae · 12 Nov 2026": who sent the source email, and when. */
export function sourceEmailLine(email: SourceEmail, timeZone?: string): string {
  const sender = email.fromName ?? email.fromEmail;
  const sent = email.sentAt ? new Date(email.sentAt) : null;
  const date =
    sent && !Number.isNaN(sent.getTime())
      ? sent.toLocaleDateString("en-GB", {
          day: "numeric",
          month: "short",
          year: "numeric",
          timeZone,
        })
      : null;
  return [sender, date].filter(Boolean).join(" · ");
}

/**
 * "HDFC Bank InstaAlerts <cc.statements@mail.hdfcbank.com>": the sender in full, for a tooltip
 * and for the password prompt, where the address tells which bank it is.
 */
export function senderOf(email: SourceEmail): string | null {
  if (email.fromName && email.fromEmail) return `${email.fromName} <${email.fromEmail}>`;
  return email.fromName ?? email.fromEmail;
}
