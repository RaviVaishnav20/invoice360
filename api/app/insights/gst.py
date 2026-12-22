"""The GST parts an Indian tax invoice prints (S-23.2).

A type extension stores them in `invoices.extras.type_fields` under these names, as printed text
("123.45"), e.g. `schemas/types/amazon.in.tax_invoice`. The admin spending view gives each as
`gst_<name>` (migration 0045). Kept apart from `app.insights.tax` so the Overview's base query can
name them without importing it.
"""

GST_PARTS = ("cgst", "sgst", "igst", "cess")
