import { expect, test, type Page, type Route } from "@playwright/test";

// The Gmail review screen (S-31.4). Gmail is never reached: the API's answers about the search,
// its page of 50 emails, the preview's text and the attachment are played here. A real search is
// the manual "Test it" step.
const PASSWORD = process.env.E2E_PASSWORD ?? "";
const USER_EMAIL = "e2e-user@example.com";
const ADMIN_EMAIL = "e2e-admin@example.com";
const SESSION_ID = "51515151-5151-4151-8151-515151515151";

test.beforeAll(() => {
  if (!PASSWORD) throw new Error("Set E2E_PASSWORD (make e2e does this).");
});

async function signIn(page: Page, email: string) {
  await page.goto("/sign-in");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByTestId("app-shell")).toBeVisible();
  await page.locator("html[data-hydrated]").waitFor({ state: "attached" });
}

// --- the played page of 50 ---

type Fields = {
  from?: [string, string];
  subject?: string;
  kind?: string | null;
  amount?: string | null;
  currency?: string;
  detail?: string | null;
  ticked?: boolean;
  decision?: string | null;
  lead?: string | null;
  markers?: string[];
  attachment?: { filename: string; encrypted: boolean };
};

function message(id: string, f: Fields) {
  const [name, address] = f.from ?? ["Shop", "deals@shop.ae"];
  return {
    id,
    gmail_message_id: `g-${id}`,
    thread_id: `t-${id}`,
    from_name: name,
    from_email: address,
    subject: f.subject ?? `About ${id}`,
    sent_at: "2026-11-02T10:00:00Z",
    snippet: `Preview of ${id}`,
    attachments: f.attachment
      ? [
          {
            filename: f.attachment.filename,
            mime_type: "application/pdf",
            size: 2048,
            encrypted: f.attachment.encrypted,
          },
        ]
      : [],
    page_no: 1,
    page_position: 0,
    label:
      f.kind === null
        ? null
        : {
            kind: f.kind ?? "promotion",
            merchant: name,
            amount: f.amount ?? null,
            currency: f.amount ? (f.currency ?? "AED") : null,
            key_detail: f.detail ?? null,
            reference: null,
            reason: `Looks like a ${f.kind ?? "promotion"}.`,
            confidence: "high",
          },
    ticked: f.ticked ?? false,
    decision: f.decision ?? null,
    group_key: f.lead ? "4051234567" : null,
    group_lead_id: f.lead ?? null,
    markers: f.markers ?? [],
  };
}

const NOON: [string, string] = ["Noon", "orders@noon.com"];
const SPECIAL = [
  message("ship", { from: ["Amazon.ae", "ship@amazon.ae"], kind: "shipping_update", lead: "inv" }),
  message("inv", {
    from: ["Amazon.ae", "auto@amazon.ae"],
    subject: "Your Amazon.ae order",
    kind: "invoice",
    amount: "349.00",
    detail: "Order #405-1234567",
    ticked: true,
    lead: "inv",
    attachment: { filename: "invoice-405.pdf", encrypted: false },
  }),
  message("pay", {
    from: ["Amazon.ae", "pay@amazon.ae"],
    kind: "payment_confirmation",
    lead: "inv",
  }),
  message("ek", {
    from: ["Emirates", "do-not-reply@emirates.com"],
    subject: "Your booking is confirmed",
    kind: "flight_booking",
    amount: "2450.00",
    detail: "DXB to BOM, 14 Dec",
    ticked: true,
    attachment: { filename: "e-ticket.pdf", encrypted: false },
  }),
  message("stmt", {
    from: ["Emirates NBD", "statements@emiratesnbd.com"],
    subject: "Your card statement",
    kind: "statement",
    ticked: true,
    attachment: { filename: "statement-nov.pdf", encrypted: true },
  }),
  message("done", {
    from: ["DEWA", "bills@dewa.gov.ae"],
    kind: "invoice",
    amount: "512.40",
    ticked: true,
    decision: "processed",
    markers: ["already_imported"],
  }),
  message("noon1", { from: NOON, kind: "receipt", amount: "89.00" }),
  message("noon2", { from: NOON, kind: "receipt", amount: "45.50" }),
  message("noon3", { from: NOON, kind: "receipt", amount: "120.00" }),
  message("otp", { from: NOON, subject: "Your sign-in code", kind: "otp" }),
  message("careem", { from: ["Careem", "pay@careem.com"], kind: "payment_confirmation" }),
  message("unread", { from: ["Someone", "someone@example.com"], kind: null }),
];
const PROMOS = Array.from({ length: 50 - SPECIAL.length }, (_, i) =>
  message(`promo${i}`, { from: [`Shop ${i}`, `deals@shop${i}.ae`] }),
);
const MESSAGES = [...SPECIAL, ...PROMOS].map((m, i) => ({ ...m, page_position: i }));

const SESSION = {
  id: SESSION_ID,
  account_id: "22222222-2222-4222-8222-222222222222",
  preset: "all_bills",
  date_range: "12m",
  query: "",
  status: "ready",
  page_no: 1,
  estimate: 1240,
  has_more: true,
  error: null,
  label_status: "done",
  created_at: "2026-12-23T08:00:00Z",
};

/** A one-page PDF saying "E-ticket". */
function pdf(): Buffer {
  const text = "BT /F1 36 Tf 72 720 Td (E-ticket) Tj ET";
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R " +
      "/Resources << /Font << /F1 5 0 R >> >> >>",
    `<< /Length ${text.length} >>\nstream\n${text}\nendstream`,
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  let out = "%PDF-1.4\n";
  const offsets: number[] = [];
  objects.forEach((body, i) => {
    offsets.push(Buffer.byteLength(out));
    out += `${i + 1} 0 obj\n${body}\nendobj\n`;
  });
  const xref = Buffer.byteLength(out);
  out += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  for (const offset of offsets) out += `${String(offset).padStart(10, "0")} 00000 n \n`;
  out += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(out, "latin1");
}

type Played = { ticks: { ticked: string[]; unticked: string[] }[]; attachments: string[] };

/** Play the API for the screen; returns what the screen sent. */
async function playGmail(page: Page): Promise<Played> {
  const played: Played = { ticks: [], attachments: [] };
  await page.route("**/api/connected-accounts", (route) =>
    route.fulfill({
      json: [
        {
          id: SESSION.account_id,
          provider: "google",
          email: "e2e.gmail@gmail.com",
          status: "connected",
          connected_at: "2026-12-01T08:00:00Z",
          last_sync_at: null,
        },
      ],
    }),
  );
  await page.route("**/api/mail/**", async (route: Route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace(/^\/api/, "");
    if (path === "/mail/presets") {
      return route.fulfill({
        json: {
          presets: [{ key: "all_bills", label: "All bills" }],
          date_ranges: [{ key: "12m", label: "Last 12 months" }],
        },
      });
    }
    if (path === "/mail/sessions/latest" || path === `/mail/sessions/${SESSION_ID}`) {
      return route.fulfill({ json: SESSION });
    }
    if (path === `/mail/sessions/${SESSION_ID}/pages/1`) {
      return route.fulfill({ json: { session: SESSION, page: 1, messages: MESSAGES } });
    }
    if (path === `/mail/sessions/${SESSION_ID}/ticks` && request.method() === "PUT") {
      const body = request.postDataJSON() as Played["ticks"][number];
      played.ticks.push(body);
      return route.fulfill({ json: { changed: [...body.ticked, ...body.unticked] } });
    }
    const bodyMatch = /^\/mail\/messages\/([^/]+)\/body$/.exec(path);
    if (bodyMatch) {
      const m = MESSAGES.find((x) => x.id === bodyMatch[1])!;
      return route.fulfill({
        json: {
          id: m.id,
          from_name: m.from_name,
          from_email: m.from_email,
          subject: m.subject,
          sent_at: m.sent_at,
          body_text: `Dear traveller,\n<b>not bold</b>\nYour booking ${m.id} is confirmed.`,
        },
      });
    }
    const attachment = /^\/mail\/messages\/([^/]+)\/attachments\/0$/.exec(path);
    if (attachment) {
      played.attachments.push(attachment[1]);
      return route.fulfill({ status: 200, contentType: "application/pdf", body: pdf() });
    }
    return route.fulfill({ status: 404, json: { detail: "Not played." } });
  });
  return played;
}

async function openScreen(page: Page): Promise<Played> {
  const played = await playGmail(page);
  await signIn(page, USER_EMAIL);
  await page.goto("/email");
  await expect(page.getByTestId("page-summary")).toHaveText("48 emails · ~1,240 found");
  return played;
}

const rows = (page: Page) => page.getByTestId("email-row");
const chip = (page: Page, name: string) =>
  page.getByRole("group", { name: "Filter" }).getByRole("button", { name: new RegExp(`^${name}`) });

test("the filter chips count the page's rows and narrow the list", async ({ page }) => {
  await openScreen(page);
  // 50 emails, 3 of them one Amazon order: 48 rows.
  await expect(rows(page)).toHaveCount(48);
  const expected: [string, number][] = [
    ["All", 48],
    ["Invoices and receipts", 5],
    ["Travel", 1],
    ["Payments", 1],
    ["Statements", 1],
    ["Order updates", 0],
    ["Not bills", 39],
    ["New", 47],
  ];
  for (const [name, count] of expected) {
    await expect(chip(page, name)).toHaveText(`${name}${count}`);
  }

  await chip(page, "Travel").click();
  await expect(chip(page, "Travel")).toHaveAttribute("aria-pressed", "true");
  await expect(rows(page)).toHaveCount(1);
  const flight = rows(page).first();
  await expect(flight).toContainText("Emirates");
  await expect(flight).toContainText("Your booking is confirmed");
  await expect(flight.getByTestId("email-detail")).toHaveText("DXB to BOM, 14 Dec");
  await expect(flight.getByTestId("email-kind")).toHaveText("Flight");
  await expect(flight.getByTestId("email-amount")).toHaveText("AED 2,450.00");
  await expect(flight.getByTestId("email-attachment")).toContainText("e-ticket.pdf");

  await chip(page, "Statements").click();
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page).first().getByLabel("Password protected")).toBeVisible();

  await chip(page, "New").click();
  await expect(rows(page).filter({ hasText: "DEWA" })).toHaveCount(0);
  await chip(page, "All").click();
  const imported = rows(page).filter({ hasText: "DEWA" });
  await expect(imported.getByTestId("email-marker")).toHaveText("Already imported");
  await expect(imported.getByRole("checkbox")).toBeDisabled();
  await expect(rows(page).filter({ hasText: "Someone" }).getByTestId("email-kind")).toHaveCount(0);
});

test("select all in a filter ticks its open rows, then clears them", async ({ page }) => {
  const played = await openScreen(page);
  await expect(page.getByTestId("selected-count")).toHaveText("4 selected");

  await chip(page, "Invoices and receipts").click();
  await page.getByRole("button", { name: "Select all in invoices and receipts" }).click();
  await expect(page.getByTestId("selected-count")).toHaveText("7 selected");
  // The ones not yet ticked; the processed DEWA bill is left alone.
  expect(played.ticks).toEqual([{ ticked: ["noon1", "noon2", "noon3"], unticked: [] }]);
  await expect(rows(page).getByRole("checkbox", { checked: true })).toHaveCount(5);

  await page.getByRole("button", { name: "Clear all in invoices and receipts" }).click();
  await expect(page.getByTestId("selected-count")).toHaveText("3 selected");
  expect(played.ticks[1]).toEqual({ ticked: [], unticked: ["inv", "noon1", "noon2", "noon3"] });

  // One tick at a time.
  await rows(page).filter({ hasText: "45.50" }).getByRole("checkbox").click();
  await expect(page.getByTestId("selected-count")).toHaveText("4 selected");
  expect(played.ticks[2]).toEqual({ ticked: ["noon2"], unticked: [] });
});

test("select all from a sender ticks every email from that address", async ({ page }) => {
  const played = await openScreen(page);
  const noon = rows(page).filter({ hasText: "89.00" });
  await noon.getByRole("button", { name: "More for Noon" }).click();
  await page.getByRole("menuitem", { name: "Select all from Noon" }).click();
  await expect(page.getByTestId("selected-count")).toHaveText("8 selected");
  expect(played.ticks).toEqual([{ ticked: ["noon1", "noon2", "noon3", "otp"], unticked: [] }]);
});

test("one order's emails are one row, with the others a click away", async ({ page }) => {
  await openScreen(page);
  const order = rows(page).filter({ hasText: "Your Amazon.ae order" });
  await expect(order).toHaveCount(1);
  await expect(order.getByRole("checkbox")).toBeChecked();
  await expect(order.getByTestId("email-group")).toHaveCount(0);
  await order.getByRole("button", { name: "+2 more about this order" }).click();
  const group = order.getByTestId("email-group");
  await expect(group.getByRole("button")).toHaveCount(2);
  await expect(group).toContainText("Shipping");
  await expect(group).toContainText("Payment");
  await order.getByRole("button", { name: "Hide" }).click();
  await expect(order.getByTestId("email-group")).toHaveCount(0);
});

test("the preview shows the email's text and the attachment's first page", async ({ page }) => {
  const played = await openScreen(page);
  expect(played.attachments).toEqual([]); // nothing is read before a preview opens

  await rows(page)
    .filter({ hasText: "Emirates" })
    .first()
    .getByText("Your booking is confirmed")
    .click();
  const panel = page.getByTestId("email-preview");
  await expect(panel.getByRole("heading", { name: "Your booking is confirmed" })).toBeVisible();
  await expect(panel).toContainText("Emirates <do-not-reply@emirates.com>");
  // Plain text: markup in an email is shown as text, never run or drawn.
  await expect(panel.getByTestId("email-body")).toContainText("<b>not bold</b>");
  await expect(panel.locator("b")).toHaveCount(0);
  await expect(panel.getByRole("img", { name: "Page 1" })).toHaveAttribute(
    "data-rendered-page",
    "1",
  );
  expect(played.attachments).toEqual(["ek"]);
  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();

  // A password-protected statement isn't fetched at all.
  await chip(page, "Statements").click();
  await rows(page).first().getByText("Your card statement").click();
  await expect(panel.getByTestId("attachment-locked")).toHaveText(
    "This PDF is password protected, so it can't be previewed here.",
  );
  await expect(panel.getByTestId("email-body")).toBeVisible();
  expect(played.attachments).toEqual(["ek"]);
});

test("the screen fits a phone", async ({ page }, info) => {
  test.skip(info.project.name !== "phone", "phone only");
  await openScreen(page);
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
  const box = await rows(page).first().getByRole("checkbox").locator("..").boundingBox();
  expect(box?.width).toBeGreaterThanOrEqual(44);
  await rows(page).filter({ hasText: "Emirates" }).first().getByText("Your booking").click();
  const panel = page.getByTestId("email-preview");
  const width = (await panel.boundingBox())?.width ?? 0;
  expect(width).toBeGreaterThanOrEqual(380 - 1);
});

test("an admin viewing as the user has no Email tab", async ({ page }) => {
  await signIn(page, ADMIN_EMAIL);
  await page.goto("/admin");
  await page.getByRole("button", { name: "View as E2E user", exact: true }).click();
  await expect(page).toHaveURL(/\/overview$/);
  await expect(page.getByRole("link", { name: "Email", exact: true })).toHaveCount(0);
  await page.goto("/email");
  await expect(page).toHaveURL(/\/overview$/);
  expect((await page.request.get("/api/mail/sessions/latest")).status()).toBe(403);
  await page.getByTestId("view-as-banner").getByRole("button", { name: "Exit" }).click();
  await expect(page).toHaveURL(/\/admin$/);
});
