Statement rules: India (IN)

- Dates are written day first: 03/04/2025 is 3 April 2025. Some statements print 03-Apr-25.
  Return dates as YYYY-MM-DD.
- The account currency is usually INR (₹, Rs., INR). Use another currency only if the statement
  prints it for the account.
- Amounts may use lakh grouping: 1,00,000.00 is "100000.00", and 12,34,567.89 is "1234567.89".
- Debits and credits may be in separate columns (Withdrawal / Deposit), or in one column marked
  Dr/Cr. Put the amount without its marker in debit or credit. A balance marked Dr on a bank
  account is overdrawn (negative); on a card statement, Cr means the bank owes the card member.
- Descriptions carry the payment rail and a reference: UPI/<ref>/<payee>, NEFT-<UTR>-<name>,
  IMPS/<ref>/<name>, POS <merchant>, ATM WDL. Copy the description as printed and put the UPI,
  UTR or IMPS reference in reference when it is printed in its own column.
- A card row in a foreign currency often prints the original amount and currency next to the INR
  amount. The row's debit or credit is the INR amount charged; put the original amount, currency,
  rate and a markup fee printed with the row in their own fields.
- EMI rows print which instalment they are, e.g. "EMI 3/12" or "3 OF 12": put 3 in instalment_no
  and 12 in instalments_total. The row converting the original purchase to EMI is a credit: copy it
  as printed.
- A reversed charge is printed as a credit, often marked REV or REVERSAL: copy it as printed.
- Account and card numbers are printed masked (XXXXXXXX7788). Only the last 4 digits are ever
  copied.
