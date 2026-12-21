// Picking or dropping a whole folder on the Upload tab (S-17.1). Each file then goes up on its own
// request into one batch, like any multi-file upload; the API checks every file's type.

/** A file to upload, with the name to show: its path inside the folder when it came from one. */
export type Picked = { file: File; name: string };

const JUNK_NAMES = new Set(["thumbs.db", "desktop.ini"]);

/** System clutter that is left out without a word: hidden files, `__MACOSX/`, Thumbs.db. Same
 * rule as the API's for ZIP entries (api/app/documents/archive.py). */
export function isClutter(path: string): boolean {
  const segments = path.split("/").filter((s) => s !== "" && s !== ".");
  if (segments.length === 0 || segments[0] === "__MACOSX") return true;
  const last = segments[segments.length - 1].toLowerCase();
  return segments.some((s) => s.startsWith(".")) || JUNK_NAMES.has(last);
}

/** Files from an `<input>`, named by their path when a folder was picked; clutter left out. */
export function fromInput(files: readonly File[]): Picked[] {
  return files
    .map((file) => ({ file, name: file.webkitRelativePath || file.name }))
    .filter((p) => !isClutter(p.name));
}

// The parts of the File and Directory Entries API that a drop gives.
type FsEntry = {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
  fullPath: string;
  file?: (ok: (f: File) => void, fail: (e: unknown) => void) => void;
  createReader?: () => {
    readEntries: (ok: (e: FsEntry[]) => void, fail: (e: unknown) => void) => void;
  };
};

function readFile(entry: FsEntry): Promise<File | null> {
  return new Promise((resolve) => {
    if (!entry.file) return resolve(null);
    entry.file(resolve, () => resolve(null));
  });
}

/** Every entry of a folder: `readEntries` gives them in chunks until it returns none. */
async function readFolder(entry: FsEntry): Promise<FsEntry[]> {
  const reader = entry.createReader?.();
  if (!reader) return [];
  const all: FsEntry[] = [];
  for (;;) {
    const chunk = await new Promise<FsEntry[]>((resolve) =>
      reader.readEntries(resolve, () => resolve([])),
    );
    if (chunk.length === 0) return all;
    all.push(...chunk);
  }
}

/** The files under `entries`, folders walked depth-first, named by their path; clutter left out
 * (a hidden folder isn't opened at all). */
export async function walkEntries(entries: readonly FsEntry[]): Promise<Picked[]> {
  const out: Picked[] = [];
  const visit = async (entry: FsEntry) => {
    const name = entry.fullPath.replace(/^\/+/, "") || entry.name;
    if (isClutter(name)) return;
    if (entry.isDirectory) {
      for (const child of await readFolder(entry)) await visit(child);
    } else if (entry.isFile) {
      const file = await readFile(entry);
      if (file) out.push({ file, name });
    }
  };
  for (const entry of entries) await visit(entry);
  return out;
}

/** The files of a drop: dropped folders are walked; plain files are kept as they are. */
export async function fromDrop(data: DataTransfer): Promise<Picked[]> {
  const items = Array.from(data.items ?? []).filter((i) => i.kind === "file");
  const entries = items.map(
    (i) => (i.webkitGetAsEntry?.() as unknown as FsEntry | null | undefined) ?? null,
  );
  // Without the entries API (or with nothing but files), use the plain file list.
  if (
    entries.length === 0 ||
    entries.some((e) => e === null) ||
    !entries.some((e) => e?.isDirectory)
  ) {
    return fromInput(Array.from(data.files));
  }
  // Entries must be taken during the drop event, before the first await (done above).
  return walkEntries(entries as FsEntry[]);
}
