---
title: Worksheet
blurb: "Numbers from the documents, added up: each one boxed on its page, with the math in the margin."
order: 35
---

For "add up the freight charges", "total the bank fees", "what did they pay in
all?", wages from W-2s, anything where someone will rely on the answer. The
code reads the numbers and does the math; you say which numbers, what each is,
and the formula. Don't do arithmetic yourself, here or in the chat.

1. **List the amounts**: `worksheet find DOC --pages 1-3`, for each document.
   (`--whole` for a tax form in whole dollars.) Each has a `loc` to put in the
   plan, and, when its line of text has only the number, what is printed beside
   it (`row`) or over it (`above`). Write the plan with a script when there are
   many.
2. **Say what each is.** Every amount gets a row with a `category`, or goes in
   `left_out` with why (running balances, subtotals, the other side of a
   transfer). When the category is a judgment call, say so in `label`, and ask
   the user about ones that could change the answer.
3. **Look at the page** for anything marked `unreadable` or `ocr_unsure`
   (`view open LOC`). Give `read_as` only for what you can see is misread: the
   reader is shown it as your correction. One marked `unread` is print OCR got
   nothing from: look at each, and if it is an amount, its `loc` with a `read_as`
   is a row. One that isn't can go in `left_out`.
4. **Check against the document.** Use its own totals: subtotal and freight make
   the total due, opening balance and deposits less withdrawals make the closing
   balance. A misread digit or a missed line shows up here. Say if there is no
   such total.
5. **Cover** the pages the amounts came from, so the reader sees that none was
   missed.

```json
{"title": "What HFS billed for hardware and freight", "intro": "…", "currency": "$",
 "rows": [
  {"id": "bolts", "amount": {"loc": "doc:…#char=512,521"}, "category": "Hardware", "label": "flange bolts"},
  {"id": "freight", "amount": {"in": "INV-2026-0347", "line": "Freight (FOB"}, "category": "Freight"},
  {"id": "due", "amount": {"in": "INV-2026-0347", "line": "TOTAL DUE"}, "category": "Printed total"}],
 "given": [{"name": "rate", "value": "1.5%", "why": "monthly interest, from the invoice's last line"}],
 "calcs": [
  {"name": "hardware", "title": "Hardware", "formula": "sum(category == 'Hardware')"},
  {"name": "billed", "title": "Billed", "formula": "hardware + freight"},
  {"name": "interest", "title": "A month's interest", "formula": "round(billed * rate, 2)"}],
 "checks": [{"formula": "billed == due", "why": "the invoice's own total"}],
 "cover": [{"in": "INV-2026-0347", "pages": [1, 1]}],
 "left_out": [{"why": "unit prices", "numbers": [{"loc": "doc:…#char=505,509"}]}]}
```

A number in a document that a formula needs (a rate, a balance) is a row, not a
`given`: `given` is only for what no document says, and the page marks it as
typed in. `worksheet --help` has the formulas.

The build's answer has the results: give the user those, and what `issues`
says. A check that doesn't hold is a finding, not a failure: look for the
misread or missed number first, then tell the user. For Excel, `worksheet xlsx
FILE -o files/x.xlsx` and `view deliver` it.
