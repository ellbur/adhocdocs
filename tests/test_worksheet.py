"""Worksheets (docs/WORKSHEETS.md): numbers read from documents, the math done by code, and every amount accounted for."""

import json
from decimal import Decimal

import pymupdf
import pytest

from adhocdocs import gallery, literate, pages, worksheet as wk, worksheetview
from adhocdocs.ingest import ingest_bytes
from adhocdocs.matter import Matter

LINES = [("Opening balance", "", "1,000.00"), ("01/03 Wire fee", "35.00", "965.00"), ("01/09 Deposit", "200.50", "1,165.50"),
         ("01/12 Wire fee", "35.00", "1,130.50"), ("Closing balance", "", "1,130.50")]


def pdf(lines, second=()):
    d = pymupdf.open()
    for ls in (lines, second) if second else (lines,):
        p = d.new_page()
        for i, cols in enumerate(ls):
            for x, t in zip((60, 300, 420), cols):
                if t:
                    p.insert_text((x, 80 + 24 * i), t)
    return d.tobytes()


def add(m, name, data):
    doc = ingest_bytes(m, data, name, {"custodian": "cust:x", "source": {"collection": "c", "path": name}})
    m.workspace.mkdir(exist_ok=True)
    return doc, Matter(m.root)


@pytest.fixture
def m(tmp_path):
    return add(Matter.create(tmp_path / "m"), "bank.pdf", pdf(LINES))[1]


def on(line, n=None):
    return {"in": "bank.pdf", "line": line, **({"n": n} if n else {})}


def plan(**kw):
    return {"title": "Fees", "currency": "$", "rows": [
        {"id": "opening", "amount": on("Opening")}, {"id": "closing", "amount": on("Closing")},
        {"amount": on("01/03", 1), "category": "Fees"}, {"amount": on("01/12", 1), "category": "Fees"},
        {"id": "deposit", "amount": on("01/09", 1), "category": "In"}],
        "calcs": [{"name": "fees", "formula": "sum(category == 'Fees')"}, {"name": "net", "formula": "deposit - fees"}],
        "checks": [{"formula": "opening + net == closing", "why": "the bank's own"}], "cover": [{"in": "bank.pdf"}],
        "left_out": [{"why": "running balance", "numbers": [on("01/03", 2), on("01/09", 2), on("01/12", 2)]}], **kw}


def sheet(m, **kw):
    return wk.Worksheet(m, wk.build(m, plan(**kw)))


def calc(m, formula, **kw):
    return sheet(m, calcs=[{"name": "x", "formula": formula}], checks=[], **kw).calcs[0].value


@pytest.mark.parametrize("text,value", [
    ("1,204.50", "1204.50"), ("$1,204.50", "1204.50"), ("(35.00)", "-35"), ("35.00-", "-35"), ("-$35", "-35"), ("85000.", "85000"),
    ("6.2%", "0.062"), (".50", "0.5"), ("1,2O4.50", None), ("1,20.50", None), ("(35.00", None), ("35 36", None), ("-(5)", None), ("", None)])
def test_a_printed_number_is_read_strictly(text, value):
    got = wk.parse(text)
    assert (got and got[0]) == (value and Decimal(value))
    assert wk.parse("1.234,56", ",")[0] == Decimal("1234.56")


def test_amounts_are_found_and_other_numbers_are_not():
    t = "02/19/2026 PO-26-0112 M10×1.25×40, 316 v5.3.4 12,000 2.85 $7 (18.00) 1.5% 555-0142 1,2O4.50 1, 204.50 40.00"
    assert [(t[x["start"]:x["end"]], x["value"] and str(x["value"])) for x in wk.find(t)] == [
        ("12,000", "12000"), ("2.85", "2.85"), ("$7", "7"), ("(18.00)", "-18.00"), ("1,2O4.50", None), ("1, 204.50", None), ("40.00", "40.00")]
    assert [x["value"] for x in wk.find("Box 1 85000", whole=True)] == [85000]


def test_the_math_and_its_trail(m):
    ws = sheet(m)
    fees, net = ws.calcs
    assert fees.value.amount == 70 and fees.value.shown == "$35.00 + $35.00" and net.value.amount == Decimal("130.50")
    assert [r.id for r in fees.rows] == ["n1", "n2"] and list(fees.running.values()) == [35, 70]
    assert ws.by_id["n1"].uses == [("fees", "+")] and ("net", "+") in ws.by_id["deposit"].uses
    assert ws.checks[0]["ok"] and not ws.issues and not ws.errors
    assert ws.cover[0]["found"] == 8 and not ws.cover[0]["loose"]


def test_a_missed_amount_and_a_check_that_fails_are_said(m):
    p = plan(left_out=[])
    p["rows"] = p["rows"][:3] + p["rows"][4:]
    ws = wk.Worksheet(m, wk.build(m, p))
    assert not ws.checks[0]["ok"] and ws.checks[0]["difference"] == 35
    assert len(ws.cover[0]["loose"]) == 4 and len(ws.issues) == 2


@pytest.mark.parametrize("formula,value", [
    ("count(category == 'Fees')", 2), ("avg(category != 'In' and amount < deposit_cap)", 35), ("max(deposit, opening)", 1000),
    ("round(deposit / months, 1)", "66.8"), ("sum(all) - opening - closing", "270.5"), ("abs(-deposit)", "200.5"),
    ("sum(n1, n2)", 70), ("sum(amount >= deposit_cap)", "2130.5"), ("sum(month in ('jan', 'feb'))", 35), ("sum(category == 'Fees' and not month == 'jan')", 35)])
def test_formulas(m, formula, value):
    given = [{"name": "months", "value": "3", "why": "w"}, {"name": "deposit_cap", "value": "$500", "why": "w"}]
    p = plan()["rows"]
    p[2]["fields"], p[3]["fields"] = {"month": "jan"}, {"month": "mar"}
    if "'feb'" in formula:
        with pytest.raises(wk.WorksheetError, match="no row's month is 'feb'"):
            calc(m, formula, rows=p, given=given)
        formula = formula.replace(", 'feb'", ",")
    assert calc(m, formula, rows=p, given=given).amount == Decimal(value)


@pytest.mark.parametrize("formula,why", [
    ("fees2", "nothing is named"), ("deposit + 35", "typed into the formula"), ("deposit * 0.0765", "typed into the formula"),
    ("sum(category == 'Feees')", "no row's category is 'Feees'"), ("sum(vendor == 'x')", "no row has a field"),
    ("deposit * opening", "two amounts of money"), ("deposit / 0", "divides by zero"), ("deposit ** 2", "can't use"),
    ("__import__('os').system('true')", "can't use"), ("sum(", "can't read"), ("[deposit][0]", "can't use"), ("deposit.real", "can't use")])
def test_a_formula_that_cant_be_trusted_stops_it(m, formula, why):
    with pytest.raises(wk.WorksheetError, match=why):
        calc(m, formula)


def test_the_number_cant_be_typed_or_be_two(m):
    with pytest.raises(wk.WorksheetError, match="unknown value"):
        sheet(m, rows=[{"amount": on("Opening"), "value": "5"}])
    with pytest.raises(wk.Unclear) as e:
        sheet(m, rows=[{"amount": {"in": "bank.pdf", "words": "Opening balance"}}, {"amount": on("Wire fee", 1)}, {"amount": on("01/03")}])
    assert [("exactly one number" in x["error"], "lines" in x["error"], "say which" in x["error"]) for x in e.value.problems] == \
        [(True, False, False), (False, True, False), (False, False, True)]
    with pytest.raises(wk.WorksheetError, match="same number"):
        sheet(m, rows=[{"amount": on("Opening")}, {"amount": on("Opening")}], calcs=[], checks=[])


def test_counting_twice_is_said(m):
    ws = sheet(m, calcs=[{"name": "fees", "formula": "sum(category == 'Fees')"}, {"name": "both", "formula": "fees + sum(all)"}], checks=[])
    assert ws.calcs[1].twice == ["n1", "n2"] and "more than once" in ws.issues[0]["error"]


def test_currencies_dont_mix(tmp_path):
    _, m = add(Matter.create(tmp_path / "m"), "bank.pdf", pdf([("a", "$5.00", ""), ("b", "£6.00", "")]))
    with pytest.raises(wk.WorksheetError, match="mixes"):
        wk.build(m, {"rows": [{"amount": on("a")}, {"amount": on("b")}], "calcs": [{"name": "x", "formula": "sum(all)"}]})


def test_a_misread_number_is_shown_as_corrected(tmp_path):
    _, m = add(Matter.create(tmp_path / "m"), "bank.pdf", pdf([("Fee", "1,2O4.50", "")]))
    rows = [{"amount": on("Fee")}]
    calcs = [{"name": "x", "formula": "sum(all)"}]
    with pytest.raises(wk.Unclear):
        wk.build(m, {"rows": rows, "calcs": calcs})
    rows[0]["read_as"] = "1,204.50"
    ws = wk.Worksheet(m, wk.build(m, {"rows": rows, "calcs": calcs}))
    assert ws.calcs[0].value.amount == Decimal("1204.50") and ws.corrected == ["n1"]
    sheets, _ = worksheetview.overlay(ws, worksheetview.Pictures(m))
    assert "corrected: the text says 1,2O4.50" in sheets[0].says[0]


def test_an_edited_file_or_changed_text_breaks_it(m):
    data = wk.build(m, plan())
    assert wk.build(m, data) == data                        # a worksheet is a plan
    data["rows"][0]["amount"]["quote"]["exact"] = "9,000.00"
    assert "does not match" in wk.Worksheet(m, data).errors[0]


@pytest.fixture
def report(m):
    path = m.workspace / "pages" / "fees.md"
    r = gallery.build(m, "worksheet", {**plan(), "intro": "Fees were :calc{#w1 of=fees}."}, path)
    assert r["problems"] == [] and r["worksheets"]
    return pages.Page(m, path)


def test_a_page_shows_it(m, report):
    body, results = pages.render(report, standalone=False)
    assert "Fees were <a" in body and "$70.00" in body and "= $35.00 + $35.00" in body
    assert "None unaccounted for" in body and body.count("adhoc-ws-strip") == 5
    assert "+ Fees: $70.00 so far" in body and "Net = $130.50" in body           # in the table, and in the margin
    assert results == [{"id": "w1", "status": "exact"}]
    assert [d for d, _ in pages.cited_docs(report)] == [report.resolved("w1").worksheet.rows[0].doc]


def test_a_wrong_use_of_one_is_broken(m, report):
    source = report.path.read_text(encoding="utf-8").replace("of=fees", "of=nope")
    report.path.write_text(source, encoding="utf-8")
    page = pages.Page(m, report.path)
    assert any(r.get("status") == "broken" for r in page.check())
    with pytest.raises(pages.PageError):
        pages.export(page, "pdf", m.workspace / "x.pdf")


@pytest.mark.parametrize("fmt", ["html", "pdf", "docx"])
def test_exports_have_it_all(m, report, fmt):
    out = m.workspace / f"fees.{fmt}"
    pages.export(report, fmt, out)
    prov = json.loads((m.workspace / f"fees.{fmt}.provenance.json").read_text(encoding="utf-8"))["worksheets"][0]
    assert prov["calculations"][0]["exact"] == "70.00" and prov["checks"][0]["holds"] and len(prov["numbers"]) == 5
    if fmt == "pdf":
        d = pymupdf.open(out)
        assert "$35.00 + $35.00" in "".join(p.get_text() for p in d) and d[-1].rect.width > 612


def test_excel_has_live_formulas_and_no_formulas_from_documents(tmp_path):
    from openpyxl import load_workbook
    _, m = add(Matter.create(tmp_path / "m"), "bank.pdf", pdf([("=HYPERLINK(1)", "5.00", ""), ("b", "6.00", "")]))
    ws = wk.Worksheet(m, wk.build(m, {"rows": [{"amount": on("=HYP")}, {"amount": on("b")}],
                                      "calcs": [{"name": "x", "formula": "sum(all)"}, {"name": "y", "formula": "x / 100"}]}))
    worksheetview.write_xlsx(ws, tmp_path / "x.xlsx")
    wb = load_workbook(tmp_path / "x.xlsx")
    assert wb["Calculations"]["B2"].value == "=SUM(Numbers!$B$2:$B$3)" and wb["Calculations"]["B3"].value == "=$B$2/100"
    line = next(c for c in wb["Numbers"][2] if str(c.value).startswith("=HYP"))
    assert line.data_type == "s"


def test_problems_reach_page_check(m, tmp_path):
    wk.save(m.workspace / "worksheets" / "w.worksheet.json", wk.build(m, plan(left_out=[])))
    p = m.workspace / "p.md"
    p.write_text("::worksheet{#w}\n", encoding="utf-8")
    pages.add_worksheet_ref(m, p, "w", "worksheets/w.worksheet.json")
    results = pages.Page(m, p).check()
    assert literate.problems(results)[0]["issues"] and "issues" in literate.summary(results)


def test_digits_ocr_was_unsure_of_are_pointed_out(tmp_path, monkeypatch):
    _, m = add(Matter.create(tmp_path / "m"), "bank.pdf", pdf([("01/14 Deposit", "6,775.40", "29:55 1:57"), ("Deposit", "5.00", "")]))
    data = wk.build(m, {"rows": [{"amount": on("01/14")}, {"amount": on("Deposit 5")}], "cover": [{"in": "bank.pdf"}],
                        "calcs": [{"name": "x", "formula": "sum(all)"}]})
    real = wk.Worksheet.geometry
    monkeypatch.setattr(wk.Worksheet, "geometry", lambda self, layer: [{**g, "conf": .3} for g in real(self, layer)])
    ws = wk.Worksheet(m, data)
    assert [x["text"] for x in ws.cover[0]["unsure"]] == ["29:55", "1:57"] and ws.to_check == ["n1", "n2"]
    sheets, _ = worksheetview.overlay(ws, worksheetview.Pictures(m))
    assert any("29:55" in s for s in sheets[0].says)


# -- what trying it on W-2s, a 1040, months of statements and a photographed invoice turned up ------------------

def scanned(text_pages, lost=()):
    """A PDF whose pages are pictures; ``lost`` pages are ones a test's OCR says nothing of."""
    src, d = pymupdf.open("pdf", pdf(*text_pages)), pymupdf.open()
    for p in src:
        n = d.new_page(width=p.rect.width, height=p.rect.height)
        n.insert_image(n.rect, stream=p.get_pixmap(dpi=150).tobytes("png"))
    return src, d


def geometry_of(src, skip=()):
    """What OCR would give for it, each word sure, but for the pages and words it loses."""
    return [{"start": 0, "end": 1, "page": i + 1, "box": [w[0] / p.rect.width, w[1] / p.rect.height, w[2] / p.rect.width, w[3] / p.rect.height], "conf": .95}
            for i, p in enumerate(src) for w in p.get_text("words") if i + 1 not in skip and w[4] not in skip]


def test_print_ocr_made_nothing_of_is_found():
    src, d = scanned((LINES, [("Monthly service charge", "12.00", "")]))
    boxes = lambda skip, n: [g["box"] for g in geometry_of(src, skip) if g["page"] == n]
    assert wk.unread(d[0], boxes((), 1)) == []                      # every word read
    lost = wk.unread(d[0], boxes(("200.50",), 1))
    assert len(lost) == 1 and abs(lost[0][0] * 595 - 300) < 4       # one amount lost
    assert len(wk.unread(d[1], [])) == 2                            # a page OCR gave nothing for: its words, and its amount
    assert wk.unread(pymupdf.open("pdf", pymupdf.open().new_page().parent.tobytes())[0], []) == []      # a blank page


def test_a_number_ocr_lost_is_taken_from_its_place_on_the_page(m):
    spot = {"in": "bank.pdf", "page": 1, "xywh": [.48, .5, .1, .02]}
    rows = plan()["rows"]
    with pytest.raises(wk.Unclear) as e:
        wk.build(m, plan(rows=rows + [{"amount": spot, "category": "Fees"}]))
    assert "give read_as" in e.value.problems[0]["error"]
    ws = sheet(m, rows=rows + [{"id": "lost", "amount": spot, "read_as": "12.00", "category": "Fees"}], checks=[])
    assert ws.calcs[0].value.amount == 82 and ws.by_id["lost"].typed and ws.by_id["lost"].page == 1
    assert ws.ordered(ws.rows)[-1].id == "lost"                     # below everything printed: last
    assert "xywh=0.48,0.5,0.1,0.02" in ws.source(ws.by_id["lost"])
    assert next(x for x in ws.record()["numbers"] if x["id"] == "lost")["from_picture"]
    sheets, _ = worksheetview.overlay(ws, worksheetview.Pictures(m))
    assert any("from the picture" in s for s in sheets[0].says)
    with pytest.raises(wk.WorksheetError, match="same number"):
        wk.build(m, plan(rows=rows + [{"amount": spot, "read_as": "12.00"}, {"amount": {**spot, "page": 1}, "read_as": "12.00"}]))


def test_a_listing_says_what_is_printed_beside_and_above(tmp_path):
    d = pymupdf.open()
    p = d.new_page()
    for x, col in ((60, ("Wire fee", "Deposit")), (300, ("35.00", "200.50"))):       # the text has a column at a time
        for i, t in enumerate(col):
            p.insert_text((x, 80 + 24 * i), t)
    p.insert_text((300, 200), "1 Wages, tips", fontsize=7)
    p.insert_text((310, 213), "61,240.55")
    m = add(Matter.create(tmp_path / "m"), "w2.pdf", d.tobytes())[1]
    a, b, c = wk.listing(m, next(iter(m.state.documents)))
    assert (a.get("row", a["line"]).split(), b.get("row", b["line"]).split()) == (["Wire", "fee", "35.00"], ["Deposit", "200.50"])
    assert c["above"] == "1 Wages, tips" and "above" not in b       # a label, not the number in the row before


def test_a_form_in_whole_dollars():
    found = lambda t: [t[x["start"]:x["end"]] for x in wk.find(t, whole=True)]
    assert found("e Benefits from Form 2441, line 126 in 2022 . . 1e 418") == ["418"]
    assert found("Add lines 1z, 2b, 7, and 8 . . 9 99926") == ["99926"]
    boxes, text = [], "25 Form(s) 1099 25b 92 . 13"
    for i, w in enumerate(text.split(" ")):
        s = sum(len(v) + 1 for v in text.split(" ")[:i])
        boxes.append({"start": s, "end": s + len(w), "page": 1, "box": [.1 * i, .1, .1 * i + .05, .11]})
    assert [text[x["start"]:x["end"]] for x in wk.Layout(boxes, text).small(0, len(text))] == ["92"]


def test_other_ways_amounts_are_printed():
    found = lambda t, d=".": [(t[x["start"]:x["end"]], x["value"] and str(x["value"])) for x in wk.find(t, decimal=d)]
    assert found("Total Rs 1939 and ₹ 319.00") == [("Rs 1939", "1939"), ("₹ 319.00", "319.00")]
    assert [v for _, v in found("3,50 € 0,75 €", ",")] == ["3.50", "0.75"]
    assert wk.parse("45,93 €", ",") == (Decimal("45.93"), "€") and wk.parse("$5 €") is None
    assert found("1 234,56", ",") == [("1 234,56", None)]           # a thousand, or one at 234,56: not for code to say
    assert found("414 38-\n1,204 50") == [("414 38-", None), ("1,204 50", None)]      # OCR lost the point
    assert found("am 21.05.14") == []


def test_a_crowded_page_has_its_notes_beside_the_numbers(tmp_path):
    lines = [(f"01/{i + 1:02} Fee {i}", f"{i + 1}.25") for i in range(28)]
    m = add(Matter.create(tmp_path / "m"), "bank.pdf", pdf(lines))[1]
    ws = wk.Worksheet(m, wk.build(m, {"rows": [{"amount": {"loc": x["loc"]}, "category": "Fees"} for x in wk.listing(m, next(iter(m.state.documents)))],
                                      "calcs": [{"name": "fees", "formula": "sum(all)"}, {"name": "again", "formula": "sum(category == 'Fees')"}]}))
    s = worksheetview.overlay(ws, worksheetview.Pictures(m))[0][0]
    assert s.height <= 612 * 842 / 595 + 1 and "; + Again" in s.says[0]
