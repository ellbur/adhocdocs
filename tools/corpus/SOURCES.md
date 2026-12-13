# Test corpus sources

The test corpus in `corpus/`: 53 story documents and 680 irrelevant ones, one
directory per custodian, about 13 MB in total. `public/` holds real US federal
government documents, kept byte-for-byte as downloaded on 2026-10-30. The other
five directories are a synthetic, fictional commercial dispute, and, mixed in
with it, the irrelevant documents described under [Noise](#noise). Paths below
are relative to `corpus/`, except the commands, which run from the top of the
repository.

## The synthetic story

Harrowgate Fastener Supply Co. (seller, Columbus OH) says it delivered one pallet
under PO-BMS-26-0112 and invoice INV-2026/0347 ($48,612.50) to Bellwether Marine
Systems, Inc. (buyer, Norfolk VA) at Dock 4 on 2026-02-24. The carrier was
Tri-County Freight Lines, BOL TCF-889104, PRO 0047-2219-6. Bellwether says "the
shipment was never received". Its dock associate José Ibáñez quarantined an
unlabeled pallet with "HFS" printed on the wrap in bay Q-3, signed the carrier's
handheld as "TK", and the pallet went back to the carrier on 2026-03-04.

Custodians:

| Directory | Person | Company |
|---|---|---|
| `okafor-d` | Dana Okafor, account manager | Harrowgate |
| `voss-r` | Raymond Voss, controller | Harrowgate |
| `muller-z` | Zoë Müller, procurement manager | Bellwether |
| `kettering-t` | Thomas Kettering, receiving supervisor | Bellwether |
| `delacroix-m` | Marcus Delacroix-Hale, general counsel | Bellwether |
| `public` | none (public records) | |

All people, companies, addresses, phone numbers (555-01xx) and domains
(`*.example`, IPs in 192.0.2.0/24) are fictional or reserved. The synthetic
documents are original works made for this corpus, with no third-party content.

## Regenerating

```
uv run --project /home/owen/adhocdocs python tools/corpus/build_synthetic.py   # synthetic docs (byte-reproducible)
uv run --project /home/owen/adhocdocs python tools/corpus/build_noise.py       # irrelevant docs (byte-reproducible)
tools/corpus/fetch_public.sh                                                   # re-download public/ (sources may change)
```

The generators sit beside this file: `build_synthetic.py` (story, most formats),
`deposition.py` (transcript), `build_noise.py` (the irrelevant documents),
`common.py` (PDF, scan, docx and eml helpers), and `outlook.py` (writers for
Outlook .msg and .pst files, from Microsoft's published specifications, since
nothing else in Python writes them).
They need the Liberation fonts from `/usr/share/fonts/liberation`, or set
`ADHOC_FONT_DIR`. Scans are rendered with PyMuPDF, given seeded numpy noise,
skew and speckle, and saved as JPEG-only PDFs.

### The web corpus

The browser demo's matter has no PDFs, so nothing in it needs OCR or a PDF
renderer. `build_web.py DIR` writes that version of the five custodians'
directories, with a `manifest.toml`; `public/` is left out. It's built on
demand, not kept in the repository:

```
uv run python tools/corpus/build_web.py DIR        # build_synthetic.py and build_noise.py with --web DIR
```

It tells the same story in other formats. Each generated PDF is a Word
document of the same name (`INV-2026-0347.docx`, the memos, the demand
letter, the notice of deposition, the pickup order in the .pst). The scans
become what the same paper would be without a scanner:
- the proof of delivery is the carrier's web page (`pod-TCF-889104.html`);
- the discrepancy report is a form typed in Word;
- the claim letter comes from Word.

The deposition is the court reporter's text transcript
(`deposition-kettering-2026-04-28.txt`), with the same page:line
citations. Email attachments follow these changes. The decoy PDFs among
the noise are Word documents too.

Facts tied to the PDFs themselves don't hold: the memos' hyphenation, the
OCR'd scans, the PDF dates. `tests/test_web_corpus.py` checks the rest:
- there is no PDF anywhere;
- the same phrases are found in the same documents;
- the transcript's citations are unchanged.

`tools/demo/build_matter.py` ingests it into the demo's matter.

## Files

Format notes: "native PDF" means the PDF has a text layer, and "image-only PDF"
means it has no text layer at all.

### public/ — downloaded, US federal government works (public domain, 17 U.S.C. § 105)

| File | Format | Source |
|---|---|---|
| `scotus-coinbase-v-suski-2024.pdf` | native PDF, 13 pp | https://www.supremecourt.gov/opinions/23pdf/602us1r26_k537.pdf |
| `scotus-smith-v-spizzirri-2024.pdf` | native PDF, 10 pp | https://www.supremecourt.gov/opinions/23pdf/601us2r22_o7jq.pdf |
| `usc-title9-arbitration-2023.pdf` | native PDF, 9 pp | https://www.govinfo.gov/content/pkg/USCODE-2023-title9/pdf/USCODE-2023-title9.pdf |
| `usc-title9-arbitration-2023.htm` | HTML (same text as the PDF above) | https://www.govinfo.gov/content/pkg/USCODE-2023-title9/html/USCODE-2023-title9.htm |
| `fr-2026-03266-water-carriers.pdf` | native PDF, 5 pp, 3-column FR layout | https://www.govinfo.gov/content/pkg/FR-2026-02-19/pdf/2026-03266.pdf |
| `fr-2024-27552-transportation-payment-audit.pdf` | native PDF, 7 pp, 3-column FR layout | https://www.govinfo.gov/content/pkg/FR-2024-11-26/pdf/2024-27552.pdf |
| `fr-2024-27115-property-broker-transparency.html` | HTML fragment, no `<title>`, ~157 KB of text | https://www.federalregister.gov/documents/full_text/html/2024/11/20/2024-27115.html |
| `txsd-lamex-foods-v-blakeman-transportation-2007.pdf` | native PDF, 8 pp (S.D. Tex. opinion) | https://www.govinfo.gov/content/pkg/USCOURTS-txsd-4_06-cv-03733/pdf/USCOURTS-txsd-4_06-cv-03733-0.pdf |
| `txsd-latshaw-drilling-v-saia-motor-freight-2013.pdf` | scanned PDF with a **noisy OCR text layer** ("UNmD STATES", "bill oflading"), 3 pp | https://www.govinfo.gov/content/pkg/USCOURTS-txsd-4_12-cv-01623/pdf/USCOURTS-txsd-4_12-cv-01623-0.pdf |
| `cbp-counterfeit-watches-louisville.html` | HTML press release, full site chrome | https://www.cbp.gov/newsroom/national-media-release/counterfeit-watches-worth-66-million-intercepted-louisville-cbp |
| `uscourts-federal-rules-of-civil-procedure.pdf` | native PDF, 142 pp (largest file, 415 KB) | https://www.uscourts.gov/sites/default/files/document/federal-rules-of-civil-procedure.pdf |

The court opinions name only corporate parties, judges and counsel. The Federal
Rules of Civil Procedure are a federal court work, published by the U.S. Government
Publishing Office for the House Judiciary Committee.

### Synthetic, generated by `tools/corpus/build_synthetic.py` (original, fictional; no restrictions)

| File | Format | Notes |
|---|---|---|
| `okafor-d/2026-02-09_RE_PO-BMS-26-0112.eml` | eml, text/plain | order acknowledgment |
| `okafor-d/2026-02-19_shipped-PO-BMS-26-0112.eml` | eml, **HTML-only** | portal shipping notice |
| `okafor-d/2026-02-24_delivered-PRO-0047-2219-6.eml` | eml, **HTML-only** | carrier delivery notice, "Signed by: TK" |
| `okafor-d/2026-03-09_RE_INV-2026-0347_past-due.eml` | eml, reply with quote | recipient's copy; `Received:` and `X-Folder` headers prepended |
| `okafor-d/2026-03-12_proof-of-delivery.eml` | eml + PDF attachment | attaches the image-only POD; nested quote |
| `okafor-d/2026-04-03_FW_Bellwether-response.eml` | eml + **.docx attachment** | attachment is byte-identical to `muller-z/response-to-demand-2026-04-02.docx` |
| `okafor-d/call-notes-bellwether-2026-03.txt` | txt | ASCII ("Zoe Muller", no accents) |
| `okafor-d/pod-TCF-889104.pdf` | **image-only PDF**, 1 p | carrier delivery receipt (scan) |
| `okafor-d/portal-order-PO-BMS-26-0112.html` | HTML | saved portal page, tables, entities (`&euml;`) |
| `voss-r/2026-03-06_INV-2026-0347_reminder.eml` | eml + PDF attachment | attachment = the invoice PDF bytes |
| `voss-r/2026-03-25_demand-letter-Bellwether.eml` | eml, multipart/alternative + PDF | |
| `voss-r/INV-2026-0347.pdf` | native PDF, 1 p | **exact duplicate** of `muller-z/INV-2026-0347.pdf` |
| `voss-r/ar-aging-2026-03-31.csv` | CSV | |
| `voss-r/credit-hold-notes.txt` | txt | |
| `voss-r/demand-letter-2026-03-25.pdf` | native PDF, 2 pp | Pellham & Stroud LLP letter |
| `voss-r/memo-collection-bellwether-2026-03-16.pdf` | native PDF, 1 p | memo v1; **hyphenated line ends** |
| `voss-r/memo-collection-bellwether-2026-03-18-rev.pdf` | native PDF, 2 pp | memo v2: **near-duplicate** of v1 (2 paragraphs added, 2 changed) |
| `voss-r/outbound-shipping-log-2026-02.csv` | CSV | |
| `voss-r/tcfl-claim-letter-2026-04-10.pdf` | **image-only PDF**, 1 p | carrier claim denial letter (scan) |
| `muller-z/2026-02-09_PO-BMS-26-0112.eml` | eml + PDF attachment | attachment = `muller-z/PO-BMS-26-0112.pdf` bytes |
| `muller-z/2026-03-09_RE_INV-2026-0347_past-due.eml` | eml, reply with quote | sender's copy of the same message as in okafor-d (same Message-ID, different bytes) |
| `muller-z/2026-03-17_RE_proof-of-delivery.eml` | eml, 3-level quoting | |
| `muller-z/INV-2026-0347.pdf` | native PDF | exact duplicate (see voss-r) |
| `muller-z/PO-BMS-26-0112.pdf` | native PDF, 2 pp | page footer "page N" |
| `muller-z/dispute-timeline-notes.txt` | txt, UTF-8 | curly quotes, accents, "→" |
| `muller-z/master-supply-agreement-2025-11-03.docx` | docx | headings, paragraphs, **2 tables** (price schedule and signature block), footer |
| `muller-z/response-to-demand-2026-04-02.docx` | docx | letter |
| `kettering-t/2026-03-02_unclaimed-pallet-Q3.eml` | eml, text/plain | |
| `kettering-t/2026-03-10_RE_dock-4-check-PO-BMS-26-0112.eml` | eml, reply with quote | |
| `kettering-t/kettering-t-mailbox-2026-04.pst` | **Outlook PST**, Unicode, 5 messages in 4 folders | see fact 14 |
| `kettering-t/dock-receiving-log-2026-02.csv` | CSV, ~45 rows | key row RCV-26-0224-07 |
| `kettering-t/dock-receiving-log-2026-03.csv` | CSV, ~50 rows | rows RCV-26-0304-01 and RCV-26-0310-04 |
| `kettering-t/dock4-camera-review-notes.txt` | txt | ASCII ("Jose Ibanez") |
| `kettering-t/receiving-discrepancy-report-RDR-0224-02.pdf` | **image-only PDF**, 2 pp | handwriting-style form, more skew and noise |
| `kettering-t/receiving-shift-roster-2026-02-23.html` | HTML | table |
| `delacroix-m/2026-03-26_FW_demand-for-payment.eml` | eml + PDF attachment | inline-forwarded header block; attachment = the demand letter bytes |
| `delacroix-m/2026-03-27_litigation-hold.eml` | eml, multipart/alternative | |
| `delacroix-m/RE LITIGATION HOLD - Harrowgate.msg` | **Outlook .msg** | Kettering's reply to the hold; its HTML is only in the compressed RTF body |
| `delacroix-m/deposition-exhibits-kettering.csv` | CSV | exhibit → file → page:line |
| `delacroix-m/deposition-kettering-2026-04-28.pdf` | native PDF, 8 pp, **25 numbered lines/page** | generated by `tools/corpus/deposition.py`; caption, appearances, Q./A., certificate |
| `delacroix-m/notice-of-deposition-kettering-2026-04-14.pdf` | native PDF, 2 pp | |
| `delacroix-m/privileged-memo-harrowgate-2026-03-27.docx` | docx | header, bulleted and numbered lists |

### Noise, generated by `tools/corpus/build_noise.py` (original, fictional; no restrictions)

A real collection is mostly not about the dispute, so each custodian's
directory also holds about 135 documents that have nothing to do with it,
more than ten for every story document. They sit beside the story files,
named the way their sources would name them (`Document3.docx`,
`New Text Document (4).txt`, `party planning v1 final.docx`,
`2025-11-20_50-off-your-next-bag-Zo.eml`). Dates run from August 2025 to
July 2026.

| Kind | Per custodian | Notes |
|---|---|---|
| Drafts | 56 | docx, txt, md and a few PDFs. Mission statements, retirement toasts, SOP fragments, HOA letters, RFP responses for other jobs, recipes, a short story, to-do lists, bare fragments ("asdf"). Many come in 2–5 versions that drop, reorder or annotate a paragraph. Authors are often "User", "Owner" or a coworker. |
| Marketing email | 26 | fictional vendors (office supply, software, airlines, trade press, bar association, benefits), HTML or multipart, with unsubscribe headers |
| Calendar | 16 + 3 | invitations with `text/calendar` parts, accept/decline replies, cancellations, and loose `.ics` files |
| Office chatter | 14 | threads about the potluck, the printer, the thermostat, fantasy football, parking-lot repaving |
| Other business | 10 | the custodian's ordinary work: Dana's other customers, Raymond's audit and bank, Zoë's other vendors, Tom's temp staffing, Marcus's NDA, trademark and lease matters |
| Newsletters | 4 | the company newsletter |
| Spreadsheets, saved pages | 4 + 2 | CSV (potluck sign-up, mileage, phone list) and HTML (weather, hotel confirmation) |

The noise leaves every story search term alone: the generator refuses text
that contains any of them (its `FORBIDDEN` list), and none of Zoë's own
messages is dated March 2026. The noise is in no fact below except where a
fact says so. Coworkers' names come from the same two companies, and many
noise emails are addressed to the custodians.

The generator lists what it writes in `tools/corpus/noise-files.txt`, and a
rerun deletes those files first. Tests that want only the story documents use
`tests/corpus_files.py`, which leaves them out.

## Known facts for tests

Matches are case-insensitive, over the extracted text: the PDF text layer,
docx body and tables, the visible text of HTML, and email headers plus the
primary body part (HTML converted to text).

1. **Phrase `"the shipment was never received"`** matches 10 files:
   - `muller-z/2026-03-09_RE_INV-2026-0347_past-due.eml` and `okafor-d/2026-03-09_RE_INV-2026-0347_past-due.eml` (original text)
   - `okafor-d/2026-03-12_proof-of-delivery.eml` (in quoted text only)
   - `muller-z/2026-03-17_RE_proof-of-delivery.eml` (new text and quoted text)
   - `kettering-t/2026-03-10_RE_dock-4-check-PO-BMS-26-0112.eml`
   - `muller-z/dispute-timeline-notes.txt`
   - `okafor-d/call-notes-bellwether-2026-03.txt`
   - `voss-r/memo-collection-bellwether-2026-03-16.pdf` and `voss-r/memo-collection-bellwether-2026-03-18-rev.pdf`
   - `delacroix-m/deposition-kettering-2026-04-28.pdf`, at **6:12–6:13**, across a line break ("…the shipment was" / "never received.")

   It also occurs, split across a line break ("…“the shipment" / "was never
   received”…"), in `voss-r/demand-letter-2026-03-25.pdf` and in its two
   attachment copies. A search that joins lines should find it there.

   The shorter **`"never received"`** matches those 10 plus 6 more:
   `voss-r/demand-letter-2026-03-25.pdf`, `voss-r/ar-aging-2026-03-31.csv`,
   `muller-z/response-to-demand-2026-04-02.docx`,
   `delacroix-m/privileged-memo-harrowgate-2026-03-27.docx`, and two real
   documents: `public/txsd-lamex-foods-v-blakeman-transportation-2007.pdf` and
   `public/txsd-latshaw-drilling-v-saia-motor-freight-2013.pdf`. The attachment
   copies of the demand letter (in two emails) and of the response .docx (in
   one email) match too.
2. **Exact duplicates (same SHA-256):** `voss-r/INV-2026-0347.pdf` ==
   `muller-z/INV-2026-0347.pdf`
   (`sha256:e0a19bceccf9335e8f1ec764b38a6120768b8120aa139c5a0160559eafe0dfa4`).
   The invoice attached to `voss-r/2026-03-06_INV-2026-0347_reminder.eml` has the
   same hash. Other attachments with the same bytes as a standalone file:
   - the demand letter, attached to 2 emails (voss-r and delacroix-m)
   - the PO, attached to the 2026-02-09 email
   - the POD, attached to the 2026-03-12 email
   - the response .docx, attached to the 2026-04-03 email
3. **Same email, different bytes:** the two `2026-03-09_RE_INV-2026-0347_past-due.eml`
   files share Message-ID `<20260309105800.5b7e@bellwethermarine.example>`, but the
   okafor-d copy has extra `Received`/`X-Folder` headers. This is a
   dedup-by-Message-ID test, not a content-hash duplicate.
4. **Near-duplicates:** `voss-r/memo-collection-bellwether-2026-03-16.pdf` and
   `…-2026-03-18-rev.pdf`. v2 adds a "Carrier position" paragraph (with the word
   "unclaimed"), and changes "Amount" and "Recommendation". Only v2 matches
   `unclaimed`, `Pruitt` and `March 24`.
5. **OCR-only, with no text layer:** `okafor-d/pod-TCF-889104.pdf`,
   `kettering-t/receiving-discrepancy-report-RDR-0224-02.pdf` (2 pp) and
   `voss-r/tcfl-claim-letter-2026-04-10.pdf`. Until OCR runs they should match
   nothing.
   - After OCR, `TCF-889104` should match the POD and the claim letter, and
     `RDR-0224-02` and `Q-3` should match the discrepancy report.
   - `tesseract` 5 with `eng` (fast) misreads "Ibáñez" as "Ibafiez" and
     "TC-26-01953" as "TG-26-01953".
   - `public/txsd-latshaw-…pdf` is a real scan with a poor existing OCR layer.
6. **Hyphenated line ends** (PyMuPDF plain text) in memo v1: `man-|ager`,
   `ini-|tials`, `pay-|ment`, `receiv-|ing`. In v2: `man-|ager`, `ini-|tials`,
   `pay-|ment` (twice), `pal-|let`. A dehyphenating search for `"initials"` or
   `"payment disputes"` should hit both memos.
   - Neither memo breaks a line at a real hyphen (the generator only allows that
     for hyphenated words without digits).
   - Part numbers wrap without a hyphen break, as "PN" / "44-C/2" across a line
     end in v1.
7. **Odd punctuation identifiers:**
   - `INV-2026/0347` matches 23 files. The file names spell it `INV-2026-0347`.
   - `PN 44-B/7` (with the "PN ") matches 10 files. Bare `44-B/7` matches 17.
   - `PN 17-K.3/A` and `PO-BMS-26-0112` also occur.
   - `TCF-889104` matches 15 synthetic files before OCR, and 17 after OCR of
     the two scans that contain it.
8. **Accents:**
   - `Zoë Müller` (NFC) matches 20 story files. Noise emails addressed to
     her bring the documents that match to 100.
   - The ASCII spelling `Zoe Muller` appears only in
     `okafor-d/call-notes-bellwether-2026-03.txt`. Accent-folding search should
     match it as well.
   - `Ibáñez` matches 5 files. `kettering-t/dock4-camera-review-notes.txt` has
     "Jose Ibanez".
9. **Curly quotes:** emails, docx files and PDFs use “ ” ’. For example, the
   memo has `“the shipment was never received.”`, and a straight-quote phrase
   query should still match it.
10. **Deposition page:line** (`delacroix-m/deposition-kettering-2026-04-28.pdf`):
    - 8 pages: caption p.1, appearances and index p.2, testimony pp.3–7,
      reporter's certificate p.8.
    - Ms. Stroud's examination begins at 3:4. Mr. Delacroix-Hale's begins at 7:8.
    - Exhibits marked: Ex. 1 at 3:22, Ex. 2 at 4:14, Ex. 3 at 5:5, Ex. 4 at
      5:23, Ex. 5 at 6:18.
    - Objection at 5:1. "Eight days." at 6:16.
    - "never received" at 6:13 and 7:17.
    - "José" at 4:6, 4:12, 4:18 and 5:14.
    - `44-B/7` at 6:24 and 6:25.
11. **Email structure:**
    - HTML-only: `okafor-d/2026-02-19_shipped-…eml` and
      `okafor-d/2026-02-24_delivered-…eml`.
    - multipart/alternative: `delacroix-m/2026-03-27_litigation-hold.eml` and
      `voss-r/2026-03-25_demand-letter-Bellwether.eml`.
    - The docx attachment is in `okafor-d/2026-04-03_FW_Bellwether-response.eml`.
    - The `From` display name `Zoë Müller` is RFC 2047-encoded.
12. **Date and field queries:**
    - These hold for the story documents. The noise adds emails throughout.
    - `custodian:kettering-t kind:email` → 8 story emails: the 2 .eml files,
      the PST's 5 messages and the message attached to one of them (78 with
      the noise).
    - Story emails dated 2026-02 → 4: the PO, the acknowledgment, the shipped
      notice and the delivered notice (32 with the noise).
    - The latest story document is the deposition, taken 2026-04-28 (PDF
      metadata date 2026-04-30). The earliest is the MSA (docx core date
      2025-11-03). The noise runs from 2025-08-04 to 2026-08-02.
13. **Cross-domain (real) documents:**
    - `"bill of lading"` matches 4 public files (both txsd opinions and both FR
      transportation documents) plus synthetic ones.
    - `arbitration` matches the FAA (pdf and htm), both SCOTUS opinions, the
      FRCP, and synthetic documents: the MSA, the demand letter, the deposition
      notice and the transcript.
    - `Carmack` matches only `public/txsd-latshaw-…pdf`.

14. **Outlook** (`tests/test_outlook.py`):
    - `kettering-t/kettering-t-mailbox-2026-04.pst` holds folders `Inbox`,
      `Inbox/Tri-County`, `Sent Items` and `Deleted Items`, and five messages:
      - `Inbox/1`: the litigation hold, a copy of
        `delacroix-m/2026-03-27_litigation-hold.eml` (same Message-ID), as
        Exchange stores internal mail: no transport headers, Exchange
        addresses with SMTP ones beside them, plain and HTML bodies.
      - `Inbox/Tri-County/1`: Tri-County's reply to Tom's 3/2 note (pickup
        3/4, driver R. Ames), with its internet headers (a `Received` line)
        and the PDF `pickup-order-PU-0304-118.pdf`.
      - `Sent Items/1`: Tom's 3/2 note to Tri-County, the same message as
        `kettering-t/2026-03-02_unclaimed-pallet-Q3.eml`.
      - `Sent Items/2`: Tom's 3/26 reply to Marcus's forward of the demand
        (privileged), with the 3/2 note attached as a message (attach
        method 5).
      - `Deleted Items/1`: a facilities notice about forklift recertification
        (irrelevant).
    - `delacroix-m/RE LITIGATION HOLD - Harrowgate.msg`: Tom confirms the hold
      and says the Dock 4 camera footage for 2/24 is overwritten after 60 days
      ("before April 25"). It has a plain body, and its HTML is only inside
      the LZFu-compressed RTF body. Its In-Reply-To is the hold notice.
    - Threads: the hold notice from both custodians is one message, and the
      .msg reply joins its thread. Tom's 3/2 note has three copies (the .eml,
      the PST's Sent Items, and the attached one).
    - José Ibáñez (fact 8) is still in no email header.

## Not obtained

- **GAO reports:** gao.gov returns HTTP 403 to non-browser clients, and govinfo's
  GAO collection stops in 2008. A Federal Register rule (2024-27552, on GSA
  transportation audit) and US Code Title 9 stand in for them.
- **A general agency press-release index:** FTC, DOJ and FMCSA listing pages
  blocked curl or returned 404. One CBP press release was fetched instead.
