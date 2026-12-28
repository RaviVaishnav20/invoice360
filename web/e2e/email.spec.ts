import { expect, test, type Page, type Route } from "@playwright/test";

import { SIGN_IN_TIMEOUT } from "./timeouts";

// The Gmail review screen (S-31.4, S-31.5). Gmail is never reached: the API's answers about the
// search, its pages of 50 emails, the preview's text, the attachment, decisions, sender rules and
// "Next 50" are played here. A real search is the manual "Test it" step. S-32.3: the "New from
// Gmail" view of the emails ongoing sync found is played the same way.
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
  await expect(page.getByTestId("app-shell")).toBeVisible({ timeout: SIGN_IN_TIMEOUT });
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
  decidedBy?: string | null;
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
            kind: f.kind ?? "other",
            merchant: name,
            amount: f.amount ?? null,
            currency: f.amount ? (f.currency ?? "AED") : null,
            key_detail: f.detail ?? null,
            reference: null,
            reason: `Looks like a ${f.kind ?? "other"}.`,
            confidence: "high",
          },
    ticked: f.ticked ?? false,
    decision: f.decision ?? null,
    decided_by: f.decidedBy ?? (f.decision ? "user" : null),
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
const OTHERS = Array.from({ length: 50 - SPECIAL.length }, (_, i) =>
  message(`other${i}`, { from: [`Shop ${i}`, `deals@shop${i}.ae`] }),
);
const MESSAGES = [...SPECIAL, ...OTHERS].map((m, i) => ({ ...m, page_position: i }));
const PAGE_2 = Array.from({ length: 50 }, (_, i) => ({
  ...message(`p2-${i}`, { from: [`Store ${i}`, `hello@store${i}.ae`], subject: `Page two ${i}` }),
  page_no: 2,
  page_position: i,
}));

const PAGE_3 = Array.from({ length: 50 }, (_, i) => ({
  ...message(`p3-${i}`, { from: [`Shop ${i}`, `hi@shop${i}.ae`], subject: `Page three ${i}` }),
  page_no: 3,
  page_position: i,
}));

const SESSION = {
  id: SESSION_ID,
  account_id: "22222222-2222-4222-8222-222222222222",
  preset: "all_bills",
  date_range: "12m",
  query: "",
  status: "ready",
  page_no: 1,
  current_page: 1,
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

// What sync found (S-32.3): newest first, one already processed by a sender rule.
const NEW_MESSAGES = [
  message("n-inv", {
    from: ["Talabat", "receipts@talabat.com"],
    subject: "Your Talabat order receipt",
    kind: "receipt",
    amount: "64.50",
    ticked: true,
  }),
  message("n-other", { from: ["Shop", "deals@shop.ae"], subject: "Community news" }),
  message("n-auto", {
    from: ["DEWA", "bills@dewa.gov.ae"],
    subject: "Your DEWA bill",
    kind: "invoice",
    amount: "512.40",
    ticked: true,
    decision: "processed",
    decidedBy: "sender_rule",
  }),
];

type Played = {
  ticks: { ticked: string[]; unticked: string[] }[];
  attachments: string[];
  decisions: { action: string; ids: string[] }[];
  rules: { sender: string; rule: string }[];
  removed: string[];
  advanced: number;
  back: number;
  fetched: number;
  syncTicks: { ticked: string[]; unticked: string[] }[];
  syncDecisions: { action: string; ids: string[] }[];
  searches: Record<string, unknown>[];
};

/** Play the API for the screen; returns what the screen sent. */
async function playGmail(
  page: Page,
  session: Partial<typeof SESSION> = {},
  fresh: typeof NEW_MESSAGES = [],
): Promise<Played> {
  const played: Played = {
    ticks: [],
    attachments: [],
    decisions: [],
    rules: [],
    removed: [],
    advanced: 0,
    back: 0,
    fetched: 0,
    syncTicks: [],
    syncDecisions: [],
    searches: [],
  };
  let state = { ...SESSION, ...session };
  const pages: Record<number, typeof MESSAGES> = { 1: MESSAGES, 2: PAGE_2, 3: PAGE_3 };
  let ruleChanged: string[] = [];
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
          date_ranges: [
            { key: "12m", label: "Last 12 months" },
            { key: "custom", label: "Custom dates" },
          ],
        },
      });
    }
    if (path === "/mail/sync/new") {
      return route.fulfill({ json: { messages: fresh, label_pending: false } });
    }
    if (path === "/mail/sync/ticks" && request.method() === "PUT") {
      const body = request.postDataJSON() as Played["ticks"][number];
      played.syncTicks.push(body);
      return route.fulfill({ json: { changed: [...body.ticked, ...body.unticked] } });
    }
    if (path === "/mail/sync/decisions") {
      const body = request.postDataJSON() as Played["decisions"][number];
      played.syncDecisions.push(body);
      return route.fulfill({ json: { changed: body.ids } });
    }
    if (path === "/mail/sessions" && request.method() === "POST") {
      const body = request.postDataJSON() as Record<string, unknown>;
      played.searches.push(body);
      state = { ...state, date_range: String(body.date_range) };
      return route.fulfill({ status: 202, json: state });
    }
    if (path === "/mail/sessions/latest" || path === `/mail/sessions/${SESSION_ID}`) {
      return route.fulfill({ json: state });
    }
    const pageMatch = new RegExp(`^/mail/sessions/${SESSION_ID}/pages/(\\d+)$`).exec(path);
    if (pageMatch) {
      const number = Number(pageMatch[1]);
      return route.fulfill({
        json: {
          session: state,
          page: number,
          label_status: "done",
          reviewed: number * 50,
          messages: pages[number] ?? [],
        },
      });
    }
    if (path === `/mail/sessions/${SESSION_ID}/ticks` && request.method() === "PUT") {
      const body = request.postDataJSON() as Played["ticks"][number];
      played.ticks.push(body);
      return route.fulfill({ json: { changed: [...body.ticked, ...body.unticked] } });
    }
    if (path === `/mail/sessions/${SESSION_ID}/decisions`) {
      const body = request.postDataJSON() as Played["decisions"][number];
      played.decisions.push(body);
      return route.fulfill({ json: { changed: body.ids } });
    }
    if (path === `/mail/sessions/${SESSION_ID}/advance`) {
      played.advanced += 1;
      const current = state.current_page + 1;
      // The page after the newest is loaded ahead; a saved page is just shown (S-34.15).
      state = { ...state, current_page: current, page_no: Math.max(state.page_no, current + 1) };
      return route.fulfill({ json: state });
    }
    if (path === `/mail/sessions/${SESSION_ID}/back`) {
      played.back += 1;
      if (state.current_page <= 1) {
        return route.fulfill({ status: 409, json: { detail: "This is the first page." } });
      }
      state = { ...state, current_page: state.current_page - 1 };
      return route.fulfill({ json: state });
    }
    if (path === `/mail/sessions/${SESSION_ID}/next`) {
      played.fetched += 1;
      return route.fulfill({ status: 202, json: { ...state, status: "loading" } });
    }
    if (path === "/mail/sender-rules" && request.method() === "PUT") {
      const body = request.postDataJSON() as Played["rules"][number];
      played.rules.push(body);
      ruleChanged = MESSAGES.filter(
        (m) =>
          m.from_email === body.sender &&
          m.decision === null &&
          (body.rule === "always_skip" || !m.ticked),
      ).map((m) => m.id);
      return route.fulfill({
        json: {
          rule: { id: "rule-1", created_at: "2026-12-23T08:00:00Z", ...body },
          changed: ruleChanged,
        },
      });
    }
    if (path === "/mail/sender-rules/rule-1" && request.method() === "DELETE") {
      played.removed.push("rule-1");
      return route.fulfill({ json: { brought_back: ruleChanged } });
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

async function openScreen(page: Page, session: Partial<typeof SESSION> = {}): Promise<Played> {
  const played = await playGmail(page, session);
  await signIn(page, USER_EMAIL);
  await page.goto("/email");
  await expect(page.getByTestId("page-summary")).toHaveText(/^Page 1 of /);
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
  // The processed DEWA bill is ticked but decided: it isn't selected.
  await expect(page.getByTestId("selected-count")).toHaveText("3 selected");

  await chip(page, "Invoices and receipts").click();
  await page.getByRole("button", { name: "Select all in invoices and receipts" }).click();
  await expect(page.getByTestId("selected-count")).toHaveText("6 selected");
  // The ones not yet ticked; the processed DEWA bill is left alone.
  expect(played.ticks).toEqual([{ ticked: ["noon1", "noon2", "noon3"], unticked: [] }]);
  await expect(rows(page).getByRole("checkbox", { checked: true })).toHaveCount(5);

  await page.getByRole("button", { name: "Clear all in invoices and receipts" }).click();
  await expect(page.getByTestId("selected-count")).toHaveText("2 selected");
  expect(played.ticks[1]).toEqual({ ticked: [], unticked: ["inv", "noon1", "noon2", "noon3"] });

  // One tick at a time.
  await rows(page).filter({ hasText: "45.50" }).getByRole("checkbox").click();
  await expect(page.getByTestId("selected-count")).toHaveText("3 selected");
  expect(played.ticks[2]).toEqual({ ticked: ["noon2"], unticked: [] });
});

test("select all from a sender ticks every email from that address", async ({ page }) => {
  const played = await openScreen(page);
  const noon = rows(page).filter({ hasText: "89.00" });
  await noon.getByRole("button", { name: "More for Noon" }).click();
  await page.getByRole("menuitem", { name: "Select all from Noon" }).click();
  await expect(page.getByTestId("selected-count")).toHaveText("7 selected");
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

// --- S-31.5: decisions, sender rules and the next page ---

const notice = (page: Page) => page.getByTestId("review-notice");

test("the actions stay on screen above the phone's navigation while the list scrolls", async ({
  page,
}) => {
  await openScreen(page);
  const actions = page.getByTestId("review-actions");
  const process = actions.getByRole("button", { name: "Process 3 selected" });
  // Seen without scrolling to the end of the 48 rows, and still after scrolling half way.
  for (const y of [0, 1500]) {
    await page.evaluate((top) => window.scrollTo(0, top), y);
    await expect(process).toBeInViewport();
    await expect(rows(page).last()).not.toBeInViewport();
    const bar = await actions.boundingBox();
    const viewport = page.viewportSize();
    expect(bar && viewport).toBeTruthy();
    // On a phone the bottom navigation is fixed below it; the bar must not hide behind it. (On a
    // desktop the "Main" navigation is the sidebar, not at the bottom.)
    const navs = await page.getByRole("navigation", { name: "Main" }).all();
    const boxes = await Promise.all(navs.map((n) => n.boundingBox()));
    const bottomNav = boxes.find((b) => b && b.y > viewport!.height / 2);
    const limit = bottomNav ? bottomNav.y : viewport!.height;
    expect(bar!.y + bar!.height).toBeLessThanOrEqual(limit + 1);
  }
});

test("process the selected, skip the rest, then undo", async ({ page }) => {
  const played = await openScreen(page);
  await page.getByRole("button", { name: "Process 3 selected" }).click();
  await expect(notice(page)).toHaveText("3 emails queued for processing.");
  expect(played.decisions).toEqual([{ action: "process", ids: ["inv", "ek", "stmt"] }]);
  const order = rows(page).filter({ hasText: "Your Amazon.ae order" });
  await expect(order.getByTestId("email-decision")).toHaveText("Queued");
  await expect(order.getByRole("checkbox")).toBeDisabled();
  await expect(page.getByTestId("selected-count")).toHaveText("0 selected");
  await expect(page.getByRole("button", { name: "Process 0 selected" })).toBeDisabled();

  // Every open email that isn't ticked, the order's other two emails too.
  await page.getByRole("button", { name: "Skip the rest" }).click();
  await expect(notice(page)).toContainText("Skipped 46 emails.");
  expect(played.decisions[1].action).toBe("skip");
  expect(played.decisions[1].ids).toHaveLength(46);
  expect(played.decisions[1].ids).toEqual(expect.arrayContaining(["ship", "pay", "other0"]));
  // Only the decided rows are left: the order, the flight, the statement and DEWA.
  await expect(rows(page)).toHaveCount(4);
  await expect(page.getByRole("button", { name: "Skip the rest" })).toBeDisabled();

  await notice(page).getByRole("button", { name: "Undo" }).click();
  await expect(rows(page)).toHaveCount(48);
  await expect(notice(page)).toHaveCount(0);
  expect(played.decisions[2]).toEqual({ action: "unskip", ids: played.decisions[1].ids });
});

test("skipped emails are hidden unless shown, and can be brought back", async ({ page }) => {
  const played = await openScreen(page);
  await page.getByRole("button", { name: "Skip the rest" }).click();
  await expect(rows(page)).toHaveCount(4);
  await expect(chip(page, "All")).toHaveText("All4");

  await page.getByRole("button", { name: "Show hidden (44)" }).click();
  await expect(rows(page)).toHaveCount(48);
  const otp = rows(page).filter({ hasText: "Your sign-in code" });
  await expect(otp.getByTestId("email-decision")).toHaveText("Skipped");
  await otp.getByRole("button", { name: "Bring back" }).click();
  expect(played.decisions.at(-1)).toEqual({ action: "unskip", ids: ["otp"] });
  await expect(otp.getByTestId("email-decision")).toHaveCount(0);
  await expect(otp.getByRole("checkbox")).toBeEnabled();

  await page.getByRole("button", { name: "Hide again" }).click();
  await expect(rows(page)).toHaveCount(5);
  await expect(page.getByRole("button", { name: "Show hidden (43)" })).toBeVisible();
});

test("promotions are hidden unless shown", async ({ page }) => {
  const sale = message("n-sale", {
    from: ["Shop", "deals@shop.ae"],
    subject: "Weekend sale",
    kind: "promotion",
  });
  await playGmail(page, {}, [...NEW_MESSAGES, sale]);
  await signIn(page, USER_EMAIL);
  await page.goto("/email?view=new");
  await expect(page.getByTestId("new-summary")).toHaveText("2 waiting for you");
  await expect(rows(page)).toHaveCount(3);
  await expect(rows(page).filter({ hasText: "Weekend sale" })).toHaveCount(0);

  await page.getByRole("button", { name: "Show hidden (1)" }).click();
  await expect(rows(page).filter({ hasText: "Weekend sale" })).toBeVisible();
  await page.getByRole("button", { name: "Hide again" }).click();
  await expect(rows(page)).toHaveCount(3);
});

test("always skip a sender hides their emails, and undo brings them back", async ({ page }) => {
  const played = await openScreen(page);
  const noon = rows(page).filter({ hasText: "89.00" });
  await noon.getByRole("button", { name: "More for Noon" }).click();
  await page.getByRole("menuitem", { name: "Always skip Noon" }).click();
  await expect(notice(page)).toContainText("Emails from orders@noon.com will always be skipped.");
  expect(played.rules).toEqual([{ sender: "orders@noon.com", rule: "always_skip" }]);
  await expect(rows(page)).toHaveCount(44);
  await expect(rows(page).filter({ hasText: "Noon" })).toHaveCount(0);

  await page.getByRole("button", { name: "Show hidden (4)" }).click();
  await expect(rows(page).filter({ hasText: "89.00" }).getByTestId("email-decision")).toHaveText(
    "Skipped by sender rule",
  );
  await page.getByRole("button", { name: "Hide again" }).click();

  await notice(page).getByRole("button", { name: "Undo" }).click();
  await expect(rows(page)).toHaveCount(48);
  expect(played.removed).toEqual(["rule-1"]);
});

test("always process a sender ticks their emails", async ({ page }) => {
  const played = await openScreen(page);
  const noon = rows(page).filter({ hasText: "89.00" });
  await noon.getByRole("button", { name: "More for Noon" }).click();
  await page.getByRole("menuitem", { name: "Always process Noon" }).click();
  await expect(notice(page)).toContainText(
    "Emails from orders@noon.com will always be selected. New ones are processed automatically.",
  );
  expect(played.rules).toEqual([{ sender: "orders@noon.com", rule: "always_process" }]);
  await expect(page.getByTestId("selected-count")).toHaveText("7 selected");

  await notice(page).getByRole("button", { name: "Undo" }).click();
  await expect(page.getByTestId("selected-count")).toHaveText("3 selected");
  expect(played.ticks.at(-1)).toEqual({ ticked: [], unticked: ["noon1", "noon2", "noon3", "otp"] });
});

test("next 50 shows the page loaded ahead at once", async ({ page }) => {
  // Page 2 was loaded and read in the background while page 1 was reviewed.
  const played = await openScreen(page, { page_no: 2 });
  await page.getByRole("button", { name: "Next 50" }).click();
  await expect(page.getByTestId("page-summary")).toHaveText(
    "Page 2 of ~25 · 100 of ~1,240 reviewed",
  );
  await expect(rows(page)).toHaveCount(50);
  await expect(rows(page).first()).toContainText("Page two 0");
  expect(played.advanced).toBe(1);
  expect(played.fetched).toBe(0); // nothing waited on Gmail
  await expect(page.getByRole("button", { name: "Loading next 50…" })).toHaveCount(0);
});

test("previous 50 goes back to a page already seen, and next 50 comes back to it", async ({
  page,
}) => {
  const played = await openScreen(page, { page_no: 2 });
  const summary = page.getByTestId("page-summary");
  const previous = page.getByRole("button", { name: "Previous 50" });
  await expect(previous).toHaveCount(0); // hidden on page 1
  await page.getByRole("button", { name: "Next 50" }).click();
  await expect(summary).toHaveText("Page 2 of ~25 · 100 of ~1,240 reviewed");
  const pageTwo = await rows(page).allInnerTexts();
  await page.getByRole("button", { name: "Next 50" }).click();
  await expect(summary).toHaveText("Page 3 of ~25 · 150 of ~1,240 reviewed");
  await expect(rows(page).first()).toContainText("Page three 0");

  await previous.click();
  await expect(summary).toHaveText("Page 2 of ~25 · 100 of ~1,240 reviewed");
  expect(await rows(page).allInnerTexts()).toEqual(pageTwo);
  await page.getByRole("button", { name: "Next 50" }).click();
  await expect(rows(page).first()).toContainText("Page three 0");
  await expect(summary).toHaveText("Page 3 of ~25 · 150 of ~1,240 reviewed");

  await previous.click();
  await expect(summary).toHaveText("Page 2 of ~25 · 100 of ~1,240 reviewed");
  await previous.click();
  await expect(summary).toHaveText("Page 1 of ~25 · 50 of ~1,240 reviewed");
  await expect(previous).toHaveCount(0);
  expect([played.advanced, played.back, played.fetched]).toEqual([3, 3, 0]); // never Gmail
});

test("the last page says there are no more", async ({ page }) => {
  await openScreen(page, { has_more: false });
  await expect(page.getByTestId("page-summary")).toHaveText("Page 1 of 1 · 50 of ~1,240 reviewed");
  await expect(page.getByText("That's every email found.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Next 50" })).toHaveCount(0);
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

// --- New from Gmail (S-32.3) ---

const viewButton = (page: Page, name: string) =>
  page.getByRole("group", { name: "View" }).getByRole("button", { name: new RegExp(`^${name}`) });

test("the notification's link opens new from Gmail, where emails are processed and skipped", async ({
  page,
}) => {
  const played = await playGmail(page, {}, NEW_MESSAGES);
  await signIn(page, USER_EMAIL);
  await page.goto("/email?view=new");

  await expect(viewButton(page, "New from Gmail")).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByTestId("new-count")).toHaveText("2");
  await expect(page.getByTestId("new-summary")).toHaveText("2 waiting for you");
  await expect(rows(page)).toHaveCount(3);
  const auto = rows(page).filter({ hasText: "Your DEWA bill" });
  await expect(auto.getByTestId("email-decision")).toHaveText("Queued by sender rule");
  // The whole view is new: no "New" chip.
  await expect(chip(page, "New")).toHaveCount(0);

  await page.getByRole("button", { name: "Process 1 selected" }).click();
  await expect(notice(page)).toHaveText("1 email queued for processing.");
  expect(played.syncDecisions).toEqual([{ action: "process", ids: ["n-inv"] }]);
  await expect(page.getByTestId("new-count")).toHaveText("1");

  await page.getByRole("button", { name: "Skip the rest" }).click();
  expect(played.syncDecisions[1]).toEqual({ action: "skip", ids: ["n-other"] });
  await expect(page.getByTestId("new-summary")).toHaveText("All caught up");
  await expect(page.getByTestId("new-count")).toHaveCount(0);
  expect(played.decisions).toEqual([]); // nothing went to the search
});

test("the switch moves between the search and new from Gmail", async ({ page }) => {
  await playGmail(page, {}, NEW_MESSAGES);
  await signIn(page, USER_EMAIL);
  await page.goto("/email");
  await expect(page.getByTestId("page-summary")).toHaveText(
    "Page 1 of ~25 · 50 of ~1,240 reviewed",
  );
  await expect(page.getByTestId("new-count")).toHaveText("2");

  await viewButton(page, "New from Gmail").click();
  await expect(page).toHaveURL(/\/email\?view=new$/);
  await expect(rows(page)).toHaveCount(3);

  await viewButton(page, "Search").click();
  await expect(page).toHaveURL(/\/email$/);
  await expect(page.getByTestId("page-summary")).toBeVisible();
});

test("a new search between two dates sends both days", async ({ page }) => {
  const played = await openScreen(page);
  await page.getByRole("button", { name: "New search" }).click();
  const form = page.getByRole("form", { name: "Search Gmail" });
  await expect(form.getByLabel("From")).toHaveCount(0);

  await form.getByLabel("Dates").selectOption("custom");
  await form.getByLabel("From").fill("2026-03-01");
  await form.getByLabel("To").fill("2026-04-30");
  await form.screenshot({ path: test.info().outputPath("custom-dates.png") });
  await form.getByRole("button", { name: "Search" }).click();

  await expect(form).toHaveCount(0);
  expect(played.searches).toEqual([
    {
      account_id: SESSION.account_id,
      preset: "all_bills",
      date_range: "custom",
      query: null,
      date_from: "2026-03-01",
      date_to: "2026-04-30",
    },
  ]);
});

test("a search over a preset range sends no dates", async ({ page }) => {
  const played = await openScreen(page);
  await page.getByRole("button", { name: "New search" }).click();
  await page
    .getByRole("form", { name: "Search Gmail" })
    .getByRole("button", { name: "Search" })
    .click();
  await expect
    .poll(() => played.searches)
    .toEqual([
      { account_id: SESSION.account_id, preset: "all_bills", date_range: "12m", query: null },
    ]);
});

test("new from Gmail says when sync hasn't found anything yet", async ({ page }) => {
  await playGmail(page);
  await signIn(page, USER_EMAIL);
  await page.goto("/email?view=new");
  await expect(page.getByTestId("new-empty")).toContainText("No new bills from Gmail yet");
  await expect(page.getByTestId("new-count")).toHaveCount(0);
});
