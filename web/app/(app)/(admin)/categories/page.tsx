import type { Metadata } from "next";

import { Categories } from "@/components/categories/categories";

export const metadata: Metadata = { title: "Categories · Invoice 360" };

export default function CategoriesPage() {
  return <Categories />;
}
