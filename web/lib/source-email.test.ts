import { describe, expect, it } from "vitest";

import { parseBatchDetail } from "@/lib/batches";
import { parseDocumentSource, senderOf, sourceEmailLine } from "@/lib/source-email";
import { parseDocumentList } from "@/lib/upload";
import { parseDocumentDetail } from "@/lib/viewer";

const SOURCE = {
  from_name: "HDFC Bank InstaAlerts",
  from_email: "cc.statements@mail.hdfcbank.com",
  subject: "Your credit card statement for November",
  sent_at: "2026-11-12T08:30:00Z",
};
const EMAIL = {
  fromName: "HDFC Bank InstaAlerts",
  fromEmail: "cc.statements@mail.hdfcbank.com",
  subject: "Your credit card statement for November",
  sentAt: "2026-11-12T08:30:00Z",
};
const GMAIL = "asha.bills@gmail.com";
const doc = { id: "d1", original_filename: "statement.pdf", status: "password_needed" };

describe("parseDocumentSource", () => {
  it("reads the email and the Gmail account", () => {
    expect(parseDocumentSource({ source_email: SOURCE, gmail_account: GMAIL })).toEqual({
      sourceEmail: EMAIL,
      gmailAccount: GMAIL,
    });
  });

  it("is empty for an upload, and ignores an account without an email", () => {
    const none = { sourceEmail: null, gmailAccount: null };
    expect(parseDocumentSource({})).toEqual(none);
    expect(parseDocumentSource({ source_email: {}, gmail_account: GMAIL })).toEqual(none);
  });
});

describe("the document parsers carry it", () => {
  const body = { ...doc, source_email: SOURCE, gmail_account: GMAIL };

  it("in the list, a batch and the detail", () => {
    const [listed] = parseDocumentList({ items: [body] });
    const batch = parseBatchDetail({ id: "b1", documents: [body] });
    const detail = parseDocumentDetail(body);
    for (const parsed of [listed, batch?.documents[0], detail]) {
      expect(parsed?.sourceEmail).toEqual(EMAIL);
      expect(parsed?.gmailAccount).toBe(GMAIL);
    }
  });

  it("not for an upload", () => {
    expect(parseDocumentDetail(doc)?.sourceEmail).toBeNull();
    expect(parseDocumentList({ items: [doc] })[0].sourceEmail).toBeNull();
  });
});

describe("how it reads", () => {
  it("names the sender and the date", () => {
    expect(sourceEmailLine(EMAIL, "UTC")).toBe("HDFC Bank InstaAlerts · 12 Nov 2026");
  });

  it("gives the sender in full, or what there is of it", () => {
    expect(senderOf(EMAIL)).toBe("HDFC Bank InstaAlerts <cc.statements@mail.hdfcbank.com>");
    expect(senderOf({ ...EMAIL, fromName: null })).toBe("cc.statements@mail.hdfcbank.com");
    expect(senderOf({ ...EMAIL, fromName: null, fromEmail: null })).toBeNull();
  });
});
