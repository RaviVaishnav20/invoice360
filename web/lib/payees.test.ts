import { describe, expect, it } from "vitest";

import {
  countsByDefault,
  emptyPayeeForm,
  parsePayee,
  parsePayees,
  payeeDetails,
  payeeForm,
  payeeFormError,
  toPayeeBody,
  type Payee,
} from "./payees";

const rahul: Payee = {
  id: "p1",
  name: "Rahul Kumar",
  pattern: "rahul kumar",
  kind: "friend",
  countsAsSpend: true,
};

describe("parsing", () => {
  it("reads payees and skips ones it can't use", () => {
    expect(
      parsePayees([
        {
          id: "p1",
          name: "Rahul Kumar",
          pattern: "rahul kumar",
          kind: "friend",
          counts_as_spend: true,
        },
        { id: "p2", name: "Mum", pattern: "mum", kind: "cousin", counts_as_spend: true },
        null,
      ]),
    ).toEqual([rahul]);
    expect(parsePayees({})).toEqual([]);
    expect(parsePayee({ id: "p3", name: "Me", kind: "own" })).toEqual({
      id: "p3",
      name: "Me",
      pattern: "",
      kind: "own",
      countsAsSpend: false,
    });
  });
});

describe("labels", () => {
  it("says who and whether it counts", () => {
    expect(payeeDetails(rahul)).toBe("Friend · Counted as spending");
    expect(payeeDetails({ ...rahul, kind: "own", countsAsSpend: false })).toBe(
      "My own account · Not counted",
    );
  });

  it("counts money to others, not to the user's own account", () => {
    expect(countsByDefault("friend")).toBe(true);
    expect(countsByDefault("merchant")).toBe(true);
    expect(countsByDefault("own")).toBe(false);
  });
});

describe("the form", () => {
  it("needs a name with letters or numbers", () => {
    expect(payeeFormError(emptyPayeeForm())).toBe("Enter a name.");
    expect(payeeFormError({ ...emptyPayeeForm(), name: "!!!" })).toBe(
      "Enter a name or pattern with letters or numbers.",
    );
    expect(payeeFormError({ ...emptyPayeeForm(), name: "!!!", pattern: "rahul@okhdfc" })).toBe(
      null,
    );
    expect(payeeFormError(payeeForm(rahul))).toBeNull();
  });

  it("sends an empty pattern as null, so the name is matched", () => {
    expect(toPayeeBody({ ...payeeForm(rahul), name: " Rahul ", pattern: "  " })).toEqual({
      name: "Rahul",
      pattern: null,
      kind: "friend",
      counts_as_spend: true,
    });
  });
});
