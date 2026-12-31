# Worksheets

*Status: a first version is built: [`worksheet.py`](../src/adhocdocs/worksheet.py) reads
the numbers and does the math, [`worksheetview.py`](../src/adhocdocs/worksheetview.py)
shows it, `worksheet --help` has the format, and `gallery show worksheet` the way to make one.*

A user wants the freight charges on a stack of invoices added up, or the fees
on a year of bank statements, or the wages on some W-2s. An answer in the chat
is worth little: nobody can tell which numbers went into it, or whether they
were added right. A **worksheet** is an answer a reader can check. It is laid
over the documents: each number is boxed where it is printed, and the margin
says how it was read and what was done with it.

## Who does what

| | |
|---|---|
| Claude | picks the numbers (by where they are), says what each is, writes the formulas |
| the code | reads each number from the document, does the math, looks for amounts that were missed |
| the reader | judges whether each number is what Claude says it is |

Claude never types a number that is in a document, and no result is stored. The
worksheet file has locators with quote fingerprints ([LOCATORS.md](LOCATORS.md));
the numbers are read and the math is done again whenever it is shown, in decimal
arithmetic. If a document's text has changed, it breaks and shows no total.

What is left to trust is Claude's judgment: whether a payment *is* a bank fee.
So the category is always beside the picture of the line.

## What a reader can check

1. **Which numbers.** Every one has a picture of its line, and opens its document.
2. **How each was read.** The number as read is next to the picture. A
   low-confidence OCR reading says so. When the text is misread, Claude can give
   the right reading (`read_as`), and it is shown as Claude's correction, with
   what the text says.
3. **What was done with them.** Each result has its formula in words and the
   arithmetic written out. In the margins, a running total follows each sum down
   the page and is carried to the next one, like an adding machine's tape.
4. **What was typed in.** A formula can hold no number but 0, 1 and 100 (and
   the places to round to). Anything else, such as a tax rate no document gives,
   is a `given`, marked as typed in, with a reason.
5. **What was missed.** For the pages a worksheet covers, the code finds
   everything that looks like an amount. Each must be on the worksheet or left
   out with a reason; any that is neither is boxed in red and listed.
6. **Whether it agrees with the document.** A `check` compares two things: the
   lines against the printed total, or opening balance, deposits and
   withdrawals against the closing balance. One that fails is shown in red.

And the reader can redo it: `worksheet xlsx` writes an Excel file with the
numbers and live formulas over them.

## Mistakes it stops

It won't build with a passage that isn't exactly one number, the same number
twice (or in two copies of a document), a category no row has (a typo would add
up to zero), two currencies added together, or money multiplied by money. It
warns when a total counts a number twice through two subtotals.

Formulas are Python's syntax for expressions, read as a tree. Only the
operations listed in `worksheet --help` are known; nothing is run as code.

## Limits

- **An OCR error with high confidence looks like any number.** Only the
  picture beside it, or a check against a printed total, shows it. A worksheet
  with no `check` rests on the reader comparing the pictures.
- **An amount OCR lost or garbled past recognizing isn't found** when looking
  for missed ones. In a trial scan "29,557.57" came out as "29:55 1:57". Digits
  OCR was unsure of are listed, and boxed in amber, for that reason.
- Whole numbers without a comma count as amounts only with `"whole": true`,
  since most are something else.
- Documents without pages (emails, spreadsheets) are on the worksheet with the
  text of their line or cell, but aren't drawn with margins.
- At most 60 pages are drawn. The table has every number.

## Not built yet

- Marking a number as checked by the user, so a second reader sees what a
  person has compared.
- The boxes and margins in the document pane itself. They are drawn in the page
  now, and a click on a box opens the document there.
