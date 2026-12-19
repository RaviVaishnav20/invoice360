import type { Metadata } from "next";

import { FxRates } from "@/components/fx-rates/fx-rates";

export const metadata: Metadata = { title: "Exchange rates · Invoice 360" };

export default function ExchangeRatesPage() {
  return <FxRates />;
}
