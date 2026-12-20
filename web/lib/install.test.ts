import { describe, expect, it } from "vitest";

import { installOffer, isIos, isStandalone } from "./install";

const IPHONE =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148";
const IPAD = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/18.0";
const ANDROID = "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 Chrome/140.0 Mobile";

describe("isIos", () => {
  it("knows an iPhone", () => expect(isIos(IPHONE)).toBe(true));
  it("knows an iPad that says it is a Mac", () => expect(isIos(IPAD, 5)).toBe(true));
  it("doesn't take a real Mac for an iPad", () => expect(isIos(IPAD, 0)).toBe(false));
  it("isn't Android", () => expect(isIos(ANDROID)).toBe(false));
});

describe("isStandalone", () => {
  it("is true in standalone display mode", () => expect(isStandalone(true)).toBe(true));
  it("is true for an iOS home-screen app", () => expect(isStandalone(false, true)).toBe(true));
  it("is false in a browser tab", () => expect(isStandalone(false, undefined)).toBe(false));
});

describe("installOffer", () => {
  const base = { standalone: false, dismissed: false, canPrompt: false, ios: false };

  it("offers Chrome's prompt when there is one", () => {
    expect(installOffer({ ...base, canPrompt: true })).toBe("prompt");
  });
  it("shows the iOS steps on an iPhone", () => {
    expect(installOffer({ ...base, ios: true })).toBe("ios");
  });
  it("offers nothing once installed or dismissed", () => {
    expect(installOffer({ ...base, canPrompt: true, standalone: true })).toBeNull();
    expect(installOffer({ ...base, ios: true, dismissed: true })).toBeNull();
  });
  it("offers nothing when the browser can't install", () => {
    expect(installOffer(base)).toBeNull();
  });
});
