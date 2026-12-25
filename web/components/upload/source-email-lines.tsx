import { cn } from "@/lib/utils";
import { senderOf, sourceEmailLine, type SourceEmail } from "@/lib/source-email";

/**
 * Where a document from Gmail came from (S-34.2): "From email · <sender> · <date>", then its
 * subject, and with `withAccount` the Gmail account it came through. The full sender address is
 * in the tooltip, so the bank can be told even when only a display name fits.
 */
export function SourceEmailLines({
  email,
  gmailAccount,
  withAccount = false,
  className,
  testId = "document-source-email",
}: {
  email: SourceEmail;
  gmailAccount: string | null;
  withAccount?: boolean;
  className?: string;
  testId?: string;
}) {
  const sender = senderOf(email);
  const tooltip = [sender, email.subject, gmailAccount && `Gmail: ${gmailAccount}`]
    .filter(Boolean)
    .join("\n");
  return (
    <span
      data-testid={testId}
      title={tooltip}
      className={cn("flex min-w-0 flex-col text-xs text-muted-foreground", className)}
    >
      <span className="truncate">From email · {sourceEmailLine(email)}</span>
      {email.subject && <span className="truncate">{email.subject}</span>}
      {withAccount && gmailAccount && <span className="truncate">Gmail · {gmailAccount}</span>}
    </span>
  );
}
