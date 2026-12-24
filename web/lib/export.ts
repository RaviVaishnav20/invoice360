// Export of the user's data (S-33.4): an Excel workbook with one sheet per kind of record, or the
// same sheets as CSV files in a ZIP. During "view as" the same links export the viewed user's
// spending only; the API decides what goes in.

export type ExportFormat = "xlsx" | "zip";

export type ExportOption = {
  format: ExportFormat;
  label: string;
  hint: string;
};

export const EXPORT_OPTIONS: readonly ExportOption[] = [
  { format: "xlsx", label: "Excel (.xlsx)", hint: "One workbook, a sheet each" },
  { format: "zip", label: "CSV (.zip)", hint: "One CSV file a sheet" },
];

/** The download link, through the /api pass-through. */
export function exportHref(format: ExportFormat): string {
  return `/api/export.${format}`;
}
