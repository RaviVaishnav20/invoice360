// Copies the data pdf.js loads at run time (S-36.10) into public/pdfjs/<version>/:
//   wasm/            decoders for JBIG2 and JPEG 2000 scans
//   cmaps/           character maps for CJK and other non-Latin text
//   standard_fonts/  the 14 standard PDF fonts, for PDFs that don't embed them
//   iccs/            colour profiles
// The version in the path lets the browser keep them for good and changes with pdfjs-dist.
// Run by `pnpm dev` and `pnpm build`; the output is git-ignored.

import { cpSync, existsSync, readFileSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const FOLDERS = ["wasm", "cmaps", "standard_fonts", "iccs"];

const web = join(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(join(web, "package.json"));
const pkgDir = dirname(require.resolve("pdfjs-dist/package.json"));
const { version } = JSON.parse(readFileSync(join(pkgDir, "package.json"), "utf8"));

const outRoot = join(web, "public", "pdfjs");
const out = join(outRoot, version);
if (FOLDERS.every((f) => existsSync(join(out, f)))) process.exit(0);

rmSync(outRoot, { recursive: true, force: true }); // older versions too
for (const folder of FOLDERS) {
  const from = join(pkgDir, folder);
  if (!existsSync(from)) throw new Error(`pdfjs-dist ${version} has no ${folder}/ folder`);
  cpSync(from, join(out, folder), { recursive: true });
}
console.log(`pdf.js ${version}: copied ${FOLDERS.join(", ")} to public/pdfjs/${version}/`);
