"""Export of a user's data as Excel or CSV (S-33.4).

`sheets` reads the data, one `Sheet` per kind of record, and `files` writes them as an XLSX
workbook (one sheet each) or a ZIP of CSV files. `GET /export.xlsx` and `GET /export.zip` serve
them (`app.export.router`).

A user exports their own data: a summary of spend per month, invoices, line items, transactions,
the spend ledger, warranties and trips. During an admin's "view as" (S-15.2) the same endpoints
export the viewed user's spending only, read as `app_admin` from the `admin_spending_*` views:
no transactions, accounts, balances or warranties, and every export is written to the audit log.
"""
