Read page {number} of {count} of this statement into the tool's fields. No image is attached: the
page is given below as its own text, taken from the PDF the bank made. Tables drawn with lines are
markdown tables with their column headers. Other text keeps its position on the page: a number
sits under the header of its column, so a value under "Debit" or "Withdrawal" is a debit and one
under "Credit" or "Deposit" is a credit. Only this page is given; the other pages are read
separately.

- Copy every transaction row on this page, in printed order, and nothing from other pages.
- A row cut off by the top or bottom of the page is copied as far as it shows here: a value that
  is on another page is null. Never guess it.
- Copy the header fields (bank, period, balances, card summary) only when this page prints them;
  otherwise they are null.
- Brought forward and carried forward lines, and page totals, go in page_totals, not in the rows.
- Copy amounts exactly as printed, to the last digit.
