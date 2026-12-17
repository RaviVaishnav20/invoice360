import type { Metadata } from "next";

import { UploadScreen } from "@/components/upload/upload-screen";

export const metadata: Metadata = { title: "Upload · Invoice 360" };

export default function UploadPage() {
  return (
    <div className="flex max-w-3xl flex-col gap-6">
      <h1 className="text-xl font-semibold">Upload</h1>
      <UploadScreen />
    </div>
  );
}
