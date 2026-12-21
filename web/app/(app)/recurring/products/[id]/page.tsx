import { Suspense } from "react";
import type { Metadata } from "next";

import { ProductPrices } from "@/components/recurring/product-prices";

export const metadata: Metadata = { title: "Product prices · Invoice 360" };

// The product id is read from the URL inside the boundary (`useParams`), so the page shell stays
// instant.
export default function ProductPricesPage() {
  return (
    <Suspense>
      <ProductPrices />
    </Suspense>
  );
}
