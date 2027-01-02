// @vitest-environment jsdom
// The Scan screen (S-36.10): photos added while a scan is sending stay, and go in the next send.

import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { UploadAttempt } from "@/lib/upload";

vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams() }));
vi.mock("@/components/scan/recent-scans", () => ({ RecentScans: () => null }));
vi.mock("@/components/scan/install-prompt", () => ({ InstallPrompt: () => null }));
vi.mock("@/lib/compress", () => ({
  compressPhoto: async (file: File) => ({ file, originalSize: file.size, compressed: false }),
}));

/** Each upload waits until the test answers it. */
const uploads: { files: readonly File[]; answer: (a: UploadAttempt) => void }[] = [];
vi.mock("@/lib/upload", async (original) => ({
  ...(await original<typeof import("@/lib/upload")>()),
  uploadFiles: (files: readonly File[]) =>
    new Promise<UploadAttempt>((answer) => uploads.push({ files, answer })),
}));

const { ScanScreen } = await import("@/components/scan/scan-screen");

const photo = (name: string) => new File(["x"], name, { type: "image/jpeg" });
const stored: UploadAttempt = {
  ok: true,
  data: {
    batchId: null,
    results: [
      {
        filename: "a.jpg",
        status: "stored",
        documentId: "d1",
        duplicateOf: null,
        reason: null,
        archive: null,
      },
    ],
  },
};

async function choose(testId: string, files: File[]) {
  const input = screen.getByTestId(testId) as HTMLInputElement;
  Object.defineProperty(input, "files", { value: files, configurable: true });
  await act(async () => {
    fireEvent.change(input);
  });
}

// The thumbnails are decorative (alt=""), so they're found by tag, not by role.
const pageNames = () =>
  Array.from(screen.getByTestId("capture-pages").querySelectorAll("img")).map((img) =>
    img.getAttribute("src"),
  );

beforeEach(() => {
  uploads.length = 0;
  let n = 0;
  URL.createObjectURL = vi.fn(() => `blob:${++n}`);
  URL.revokeObjectURL = vi.fn();
});
afterEach(cleanup);

describe("ScanScreen", () => {
  it("keeps photos added while a scan is sending, and sends them next", async () => {
    render(<ScanScreen />);
    await choose("scan-input", [photo("a.jpg")]);
    expect(pageNames()).toEqual(["blob:1"]);

    fireEvent.click(screen.getByRole("button", { name: /done/i }));
    expect(uploads).toHaveLength(1);
    expect(uploads[0].files.map((f) => f.name)).toEqual(["a.jpg"]);

    // While it sends, a photo is chosen as a page of the same kind of scan.
    fireEvent.click(screen.getByRole("checkbox", { name: /these are one invoice/i }));
    await choose("choose-input", [photo("b.jpg")]);
    expect(pageNames()).toEqual(["blob:1", "blob:2"]);

    await act(async () => uploads[0].answer(stored));
    // The sent page has gone; the new one stays, ready for the next Done.
    expect(pageNames()).toEqual(["blob:2"]);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:1");
    expect(URL.revokeObjectURL).not.toHaveBeenCalledWith("blob:2");

    fireEvent.click(screen.getByRole("button", { name: /done/i }));
    expect(uploads[1].files.map((f) => f.name)).toEqual(["b.jpg"]);
  });

  it("keeps every page when the send fails, so Done can be tried again", async () => {
    render(<ScanScreen />);
    await choose("scan-input", [photo("a.jpg")]);
    fireEvent.click(screen.getByRole("button", { name: /done/i }));
    await act(async () => uploads[0].answer({ ok: false, status: 0, message: "Offline." }));
    expect(pageNames()).toEqual(["blob:1"]);
    expect(within(screen.getByTestId("capture-tray")).getByRole("alert").textContent).toBe(
      "Offline.",
    );
  });
});
