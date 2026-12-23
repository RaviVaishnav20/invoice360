import { describe, expect, it } from "vitest";

import { initials, parseUser } from "./user";

describe("parseUser", () => {
  const body = {
    id: "0b6c2a8e-0000-4000-8000-000000000000",
    email: "you@example.com",
    display_name: "You",
    role: "admin",
    display_currency: "AED",
    home_country: null,
  };

  it("keeps only what the web app needs", () => {
    expect(parseUser({ ...body, must_change_password: true })).toEqual({
      id: body.id,
      email: "you@example.com",
      displayName: "You",
      role: "admin",
      displayCurrency: "AED",
      homeCountry: null,
      mustChangePassword: true,
      notifyWarrantyExpiry: true,
      notifyReturnWindow: true,
      notifyContractEnd: true,
      notifyMissingInvoice: true,
      notifyCardDue: true,
      viewAs: null,
    });
  });

  it("reads the reminder preferences, on unless turned off", () => {
    expect(
      parseUser({ ...body, notify_warranty_expiry: false, notify_return_window: true }),
    ).toMatchObject({ notifyWarrantyExpiry: false, notifyReturnWindow: true });
    expect(parseUser(body)).toMatchObject({ notifyWarrantyExpiry: true, notifyReturnWindow: true });
    expect(parseUser({ ...body, notify_contract_end: false })?.notifyContractEnd).toBe(false);
    expect(parseUser(body)?.notifyContractEnd).toBe(true);
    expect(parseUser({ ...body, notify_missing_invoice: false })?.notifyMissingInvoice).toBe(false);
    expect(parseUser(body)?.notifyMissingInvoice).toBe(true);
    expect(parseUser({ ...body, notify_card_due: false })?.notifyCardDue).toBe(false);
    expect(parseUser(body)?.notifyCardDue).toBe(true);
  });

  it("reads the user an admin is viewing as", () => {
    const viewAs = { id: "u2", display_name: "Asha" };
    expect(parseUser({ ...body, view_as: viewAs })?.viewAs).toEqual({
      id: "u2",
      displayName: "Asha",
    });
    expect(parseUser({ ...body, view_as: { id: "u2" } })?.viewAs).toBeNull();
  });

  it("treats a missing must_change_password as false", () => {
    expect(parseUser({ ...body, home_country: "AE" })).toMatchObject({
      homeCountry: "AE",
      mustChangePassword: false,
    });
  });

  it.each([
    null,
    "x",
    {},
    { ...body, role: "owner" },
    { ...body, display_name: 1 },
    { ...body, display_currency: undefined },
    { ...body, home_country: 7 },
  ])("rejects %j", (value) => {
    expect(parseUser(value)).toBeNull();
  });
});

describe("initials", () => {
  it.each([
    ["Ravi Kumar Sharma", "RS"],
    ["you", "Y"],
    ["  ", "?"],
    ["Demo user (UAE)", "DU"],
    ["( )", "?"],
  ])("%s → %s", (name, expected) => {
    expect(initials(name)).toBe(expected);
  });
});
