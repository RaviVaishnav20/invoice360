import { notFound } from "next/navigation";

/** Any address no page matches (S-35.8): shown inside the app, with its menu, by not-found.tsx. */
export default function Missing(): never {
  notFound();
}
