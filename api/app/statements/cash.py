"""The cash pool (S-27.4, architecture §10.3).

A cash withdrawal is spend under "Cash", in the currency of the cash: the foreign currency when
the bank printed one (cash taken abroad), otherwise the row's. Receipts paid in cash would count
that money a second time, so each calendar month and currency they draw down a pool:

- **Pool.** The month's withdrawals in that currency (rows typed `cash_withdrawal` that count as
  spend: a withdrawal taken to an exchange house is an own transfer, S-27.2, and never joins).
- **Cash receipts.** Invoices with `payment_method = cash` that count in totals, in the same
  currency, by their spend day's month.
- **Drawn** = the receipts, but never more than the pool and never below zero. **Unaccounted** =
  the pool less what was drawn: the Overview shows it as "Cash (unaccounted)". Receipts beyond
  the pool simply count as normal invoice spend.

So AED 500 withdrawn and a AED 120 cash restaurant receipt give Restaurants 120 (the invoice) and
Cash (unaccounted) 380, 500 in all.

The unaccounted amount in AED is the month's withdrawals in AED times unaccounted ÷ withdrawn,
spread over the withdrawals in proportion to their amounts, so each keeps its day and its account's
country for date ranges, the trend and the country filter. A withdrawal without an AED amount (no
rate yet) still fills the pool but adds no AED. The `spend_ledger` view (S-29.1, migration 0062)
works the pools out: its `cash` lines are the unaccounted cash (`app.ledger`).
"""

CASH = "cash"  # `invoices.payment_method` of a receipt paid in cash
