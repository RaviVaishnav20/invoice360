Read page {number} of {count} of this statement into the tool's fields. Only this page is
attached; the other pages are read separately.

- Copy every transaction row printed on this page, in printed order, and nothing from other pages.
- A row cut off by the top or bottom of the page is copied as far as it shows here: a value that
  is on another page is null. Never guess it.
- Copy the header fields (bank, period, balances, card summary) only when this page prints them;
  otherwise they are null.
- Brought forward and carried forward lines, and page totals, go in page_totals, not in the rows.
