import { Suspense } from "react";
import type { Metadata } from "next";

import { ScanScreen } from "@/components/scan/scan-screen";

export const metadata: Metadata = { title: "Scan · Invoice 360" };

export default function ScanPage() {
  return (
    <div className="mx-auto flex w-full max-w-md flex-col gap-6">
      <h1 className="text-xl font-semibold">Scan</h1>
      <Suspense>
        <ScanScreen />
      </Suspense>
    </div>
  );
}
