Region rules: India (IN)

- Dates are written day first: 03/04/2025 is 3 April 2025. Return dates as YYYY-MM-DD.
- The currency is the Indian rupee: ₹, Rs, Rs. and INR all mean INR.
- Amounts may use lakh grouping: 1,00,000.00 is "100000.00" and 12,34,567.89 is "1234567.89".
- GST is split into CGST and SGST (within a state, each half of the rate) or IGST (between
  states). tax_total is the sum of every GST part printed. A line's tax_rate is the full GST rate
  (CGST + SGST, or IGST), e.g. "18.00", not the half rate. Cess, when printed, is part of tax.
- A GSTIN is 15 characters: 2-digit state code, 10-character PAN, then 3 characters
  (e.g. 27AAAPA1234A1Z5). Copy it exactly; it is not an invoice number.
- HSN (goods) and SAC (services) codes are 4–8 digits printed per line. They are not quantities
  or prices.
- "MRP" is the printed maximum retail price, not what was paid. Use the selling price or
  amount column for unit_price and line_total.
- "Round off" lines adjust the total to whole rupees; the grand total is the amount after it.
