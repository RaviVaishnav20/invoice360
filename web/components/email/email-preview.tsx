"use client";

import { useEffect, useState } from "react";
import { Lock } from "lucide-react";

import { PdfPage } from "@/components/viewer/pdf-page";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { callApi } from "@/lib/api";
import {
  attachmentUrl,
  bodyPath,
  mainAttachment,
  parseBody,
  previewKind,
  senderName,
  sentDate,
  type Body,
  type Email,
} from "@/lib/mail-review";

export const BODY_GONE = "The email's text isn't kept once you've decided about it.";
export const LOCKED = "This PDF is password protected, so it can't be previewed here.";

/**
 * The preview (S-31.4): the email's text and page 1 of its attachment, read only when the panel
 * opens. The text is plain text (the API keeps no HTML), so nothing in an email can run here.
 */
export function EmailPreview({ email, onClose }: { email: Email | null; onClose: () => void }) {
  return (
    <Sheet open={email !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent data-testid="email-preview">
        {email && <PreviewBody key={email.id} email={email} />}
      </SheetContent>
    </Sheet>
  );
}

function PreviewBody({ email }: { email: Email }) {
  const [body, setBody] = useState<Body | null>(null);
  const [error, setError] = useState<string | null>(null);
  const attachment = mainAttachment(email);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", bodyPath(email.id)).then((result) => {
      if (!live) return;
      if (result.ok) setBody(parseBody(result.data));
      else setError(result.message);
    });
    return () => {
      live = false;
    };
  }, [email.id]);

  return (
    <>
      <div className="flex flex-col gap-0.5 border-b py-3 pr-12 pl-4">
        <SheetTitle className="truncate">{email.subject ?? "(no subject)"}</SheetTitle>
        <SheetDescription className="break-words">
          {senderName(email)}
          {email.fromEmail && email.fromName ? ` <${email.fromEmail}>` : ""}
          {email.sentAt ? ` · ${sentDate(email.sentAt)}` : ""}
        </SheetDescription>
      </div>
      <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-4">
        {email.label?.reason && (
          <p className="text-xs text-muted-foreground" data-testid="email-reason">
            {email.label.reason}
          </p>
        )}
        {attachment && (
          <section aria-label="Attachment" className="flex flex-col gap-2">
            <h3 className="text-sm font-medium">{attachment.attachment.filename}</h3>
            <AttachmentPreview email={email} index={attachment.index} />
          </section>
        )}
        <section aria-label="Email text" className="flex flex-col gap-2">
          {error ? (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          ) : body === null ? (
            <p className="text-sm text-muted-foreground">Loading…</p>
          ) : body.bodyText === null ? (
            <p className="text-sm text-muted-foreground">{BODY_GONE}</p>
          ) : (
            <p
              className="text-sm break-words whitespace-pre-wrap text-foreground"
              data-testid="email-body"
            >
              {body.bodyText}
            </p>
          )}
        </section>
      </div>
    </>
  );
}

function AttachmentPreview({ email, index }: { email: Email; index: number }) {
  const attachment = email.attachments[index];
  const kind = previewKind(attachment);
  const url = attachmentUrl(email.id, index);
  const message = (text: string) => (
    <p className="text-sm text-muted-foreground" data-testid="attachment-unavailable">
      {text}
    </p>
  );
  if (kind === "locked") {
    return (
      <p
        className="inline-flex items-center gap-1.5 text-sm text-muted-foreground"
        data-testid="attachment-locked"
      >
        <Lock className="size-4" aria-hidden />
        {LOCKED}
      </p>
    );
  }
  if (kind === "none") return message("This attachment can't be previewed here.");
  return (
    <div className="flex h-[28rem] max-h-[60vh] w-full items-center justify-center rounded-md bg-muted p-2">
      {kind === "pdf" ? (
        <PdfPage url={url} page={1} onLoaded={() => undefined} fallback={message} />
      ) : (
        // eslint-disable-next-line @next/next/no-img-element -- an API image, not a static asset
        <img src={url} alt={attachment.filename} className="max-h-full max-w-full object-contain" />
      )}
    </div>
  );
}
