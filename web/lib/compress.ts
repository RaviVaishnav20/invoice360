// Shrinking camera photos in the browser before they go up (S-16.2): a 4 MB phone photo becomes
// about 400–600 KB, which is plenty for reading a receipt.

/** The long edge a photo is shrunk to. */
export const MAX_LONG_EDGE = 2000;
/**
 * A tall receipt is never shrunk below this short edge, so it stays well above the quality
 * gate's minimum (`quality_min_short_edge` in api/app/config.py, 600 px).
 */
export const MIN_SHORT_EDGE = 1000;
export const JPEG_QUALITY = 0.8;

/** Photo types worth re-encoding. PNGs (screenshots, cut into tiles later) and PDFs go as-is. */
const PHOTO_TYPES: ReadonlySet<string> = new Set([
  "image/jpeg",
  "image/webp",
  "image/heic",
  "image/heif",
]);
const PHOTO_EXTENSIONS = /\.(jpe?g|webp|heic|heif)$/i;

/** Whether `file` is a photo to compress before upload. */
export function shouldCompress(file: { type: string; name: string }): boolean {
  if (file.type) return PHOTO_TYPES.has(file.type.toLowerCase());
  // Some phones send HEIC without a type.
  return PHOTO_EXTENSIONS.test(file.name);
}

/**
 * The size to draw a `width`×`height` photo at: the long edge at most MAX_LONG_EDGE, but the short
 * edge not below MIN_SHORT_EDGE. Never larger than the original.
 */
export function targetSize(width: number, height: number): { width: number; height: number } {
  const long = Math.max(width, height);
  const short = Math.min(width, height);
  if (long <= 0 || short <= 0) return { width, height };
  const byLong = MAX_LONG_EDGE / long;
  const byShort = MIN_SHORT_EDGE / short;
  const scale = Math.min(1, Math.max(byLong, byShort));
  return { width: Math.round(width * scale), height: Math.round(height * scale) };
}

/** `name` with its extension replaced by `.jpg`. */
export function jpegName(name: string): string {
  const base = name.replace(/\.[^./\\]+$/, "");
  return `${base || "scan"}.jpg`;
}

export type Compressed = { file: File; originalSize: number; compressed: boolean };

/**
 * `file` re-encoded as a JPEG at `targetSize`, upright (the rotation the camera recorded is
 * applied, and EXIF, GPS included, is dropped). The original comes back unchanged when it isn't
 * a photo, the browser can't decode it (e.g. HEIC outside Safari) or the result isn't smaller.
 */
export async function compressPhoto(file: File): Promise<Compressed> {
  const unchanged: Compressed = { file, originalSize: file.size, compressed: false };
  if (!shouldCompress(file) || typeof createImageBitmap === "undefined") return unchanged;
  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    return unchanged;
  }
  try {
    const { width, height } = targetSize(bitmap.width, bitmap.height);
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context) return unchanged;
    context.imageSmoothingQuality = "high";
    context.drawImage(bitmap, 0, 0, width, height);
    const blob = await new Promise<Blob | null>((resolve) =>
      canvas.toBlob(resolve, "image/jpeg", JPEG_QUALITY),
    );
    if (!blob || blob.size >= file.size) return unchanged;
    const out = new File([blob], jpegName(file.name), {
      type: "image/jpeg",
      lastModified: file.lastModified,
    });
    return { file: out, originalSize: file.size, compressed: true };
  } finally {
    bitmap.close();
  }
}
