# The Report Gallery

*Status: a first version is built: [`gallery/`](../src/adhocdocs/gallery) has the
recipes and the code that runs them, `gallery --help` the usage, and `view
gallery` shows them.*

The prompt is the interface (Principle 1), so a user has to know what to ask
for. "Write me something about the pallet" is easy to say. "Make a table of
who knew what, by date, citing the first document that shows each" isn't,
until one has been seen. The **gallery** shows the kinds of report Claude can
build as pictures to pick from. The user points, and Claude does the work.

## In one exchange

1. The user asks for a report on the missing pallet.
2. Claude shows the gallery, with the kinds that suit first: `view gallery
   two-sides proof-chart --about "the Q-3 pallet"`.
3. The user clicks a card and says "this one", with anything they want done
   differently. The click only selects: nothing is copied or typed for them.
   `view this` gives Claude the card's recipe and what the report is about
   ([THIS.md](THIS.md)), and the line at the bottom of the viewer names it.
4. Claude reads the recipe (`gallery show`), finds the passages, and builds
   the report (`gallery build`).

The user can also open the gallery without asking, from the overview. In a
gallery shown in OpenCode's chat, a card clicked is "this" until the user
turns to a pane.

## Recipes

A recipe is like an agent skill: a directory with instructions in Markdown
(`RECIPE.md`), a picture for its card (`icon.svg`) and code (`build.py`).

| Recipe | Shows | Made of |
|---|---|---|
| `chronology` | what happened, in order | a page, and a timeline of the same entries |
| `two-sides` | each side's words on each issue, next to each other | a page |
| `proof-chart` | what has to be shown, for and against, and the gaps | a page |
| `worksheet` | numbers from the documents, added up, with the math in the margins | a page, and a [worksheet](WORKSHEETS.md) |
| `who-knew` | people across, facts down, the first document for each | a page |
| `cast` | who everyone is | a page |
| `themes` | an overview in cards | a page of clusters, and lists |
| `key-documents` | the few that matter, pictured | a page, and a list |
| `traffic` | who was writing, and when | a timeline |
| `connections` | how people and companies connect | the relationship diagram |
| `explore` | a way in, room by room | an explore map |

The last two have no code: the `view` commands already do the work, and the
recipe says when to use them and what to do first.

## Correct by construction

Claude is free to choose, arrange and customize, but not to type a quotation.
What keeps it so:

- **A plan has passages, not quotations.** Claude writes a JSON plan: its own
  words (what happened, why it matters) and passages, each saying *where* a
  document's words are, as `page ref add` takes them (a locator, or roughly
  the first words).
- **The code writes references.** The `Builder` finds each passage in the
  store and writes a page ([PAGES.md](PAGES.md)) or list file
  ([LISTS.md](LISTS.md)). The words are filled in when it is shown, as in any
  page. A recipe has no way to give a quotation's text.
- **It fails loudly.** A passage that isn't found, or could be several, stops
  the build. Nothing is written, and the candidates are listed.
- **What can be worked out is.** A proof chart's status comes from what is
  cited, a cell's date from its document, a theme's count from its search.
- **Nothing cited says so.** An empty cell is "no statement cited" or a dash,
  with a note that it isn't proof of absence. A recorded search shows what
  was looked for.

Because the result is an ordinary page or list, everything else works on it:
`page check`, export to Word with provenance, clicks to the source, "edit
this". A customized recipe has the same guarantees, since they come from
pages and not from the recipe.

As for any page, this doesn't show that a passage supports the point it is
cited for. That is for the reader, one click away. Claude's own words are
its own too: `page check` warns about prose in quotation marks.

## Customizing

`gallery copy NAME NEW` copies a recipe to `gallery/NEW/` in the workspace, for
Claude to change: other columns, another order, a layout the user asked for
twice. It is in the gallery from then on, marked as made for this matter. A
copy under the same name replaces the original here.

Recipes in the workspace are Claude's to write, and the gallery is also shown
by the host (from the overview). So showing it only reads text and pictures,
never follows a link out of a recipe's directory, and never runs `build.py`.
That runs in the session, like any script of Claude's. The viewer removes
anything in an icon that isn't a shape.

## Not built yet

- Recipes shared between matters: a firm's own, set up on the host.
- Charts of numbers (amounts by month). [Interpretations](DATA.md) can
  already draw one from a decoded file.
- The user's own thumbnail: a small picture of the last report made with a
  recipe, on its card.
