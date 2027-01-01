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
   out with a reason; any that is neither is boxed in red and listed. On a scan
   it also looks for print OCR made nothing of (`unread`), since an amount OCR
   lost leaves no text to find; those places are boxed in amber. Claude can take
   a number from one, with `read_as`, and the reader sees that it did.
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
- **An amount OCR garbled past recognizing is only flagged.** In a trial scan
  "29,557.57" came out as "29:55 1:57". Digits OCR was unsure of are listed, and
  boxed in amber, for that reason. So is print it read nothing from, which also
  turns up stamps, rules and the odd checkbox.
- On a form in whole dollars (`"whole": true`) years and the numbers of forms
  and lines don't count as amounts, and a number under 100 does only right after
  its line's number (`25b 92`).
- A worksheet has one way of writing decimals: a German invoice and an American
  one need a worksheet each.
- Documents without pages (emails, spreadsheets) are on the worksheet with the
  text of their line or cell, but aren't drawn with margins.
- At most 60 pages are drawn. The table has every number.

## What it has been tried on

Three W-2s (two scanned, one tilted), the IRS's 2022 Form 1040 filled in and
then scanned, three months of scanned statements, six published invoices (US,
Indian, French, German), and one of those as a badly lit photograph. The results
were compared with what the documents were made from. What that changed:

- The text of a statement or a form often has a column at a time, so an amount's
  line of *text* is the amount alone. `worksheet find` says what is printed
  beside it (`row`) and the label over it (`above`), from where the words are.
- OCR returned nothing for a last page with two lines on it, in all three
  statements, and lost the whole amounts column of the photograph. Nothing said
  so until `unread`.
- "414.38-" was read as "414 38-", and is now listed as unreadable.
- A statement page with forty numbers on it has short notes, so that each is
  beside its number.

## Not built yet

- Marking a number as checked by the user, so a second reader sees what a
  person has compared.
- The boxes and margins in the document pane itself. They are drawn in the page
  now, and a click on a box opens the document there.
