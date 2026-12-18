Style guide:

- Field names are snake_case English, 2 to 40 characters, starting with a letter: seller_trn,
  store_code, cgst, hsn_code. No merchant name in a field name.
- Field kinds: amount (money as printed, two decimals), date (YYYY-MM-DD), integer, boolean,
  enum (a short closed list of lower-case values), string (anything else; give a pattern only when
  the format is fixed, e.g. "^[0-9]{15}$" for a UAE TRN).
- Every field is optional: its description ends with "Null if not printed."
- Descriptions are one plain sentence saying what is printed and where.
- Merchant rules are short, direct bullets of one or two sentences, in the style "invoice_no is the
  'Bill No' at the top right." No rule repeats a general rule (amount format, dates, nulls).
- Never add a field for a customer's name, address, phone, email, loyalty or membership number,
  or a full card or account number.
