import type { Metadata } from "next";

import { UploadScreen } from "@/components/upload/upload-screen";

export const metadata: Metadata = { title: "Upload · Invoice 360" };

export default function UploadPage() {
  return (
    <div className="flex max-w-3xl flex-col gap-section">
      <h1 className="page-title">Upload</h1>
      <UploadScreen />
    </div>
  );
}
