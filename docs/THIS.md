# "This"

When the user says *this* ("edit this", "who's this?", "explore this"),
Claude asks the viewer what they mean: `view this`. It is one answer for
every pane, not a command per kind of pane, and it has two properties:

- **It starts narrow and widens.** It is like a zipper on the whole
  window, opened at the selection. First comes the narrowest thing
  selected (`this`), and then what is around it, layer by layer outward
  (`around`): the paragraph and its heading, then the page or document,
  then the list it was opened from, then the window. Only two layers come
  by default, so Claude isn't flooded. `--out N` asks for more; `more`
  says how many there are.
- **It is absolute.** Claude can act on "this" without searching for it.
  The viewer knows what it drew. The host knows what it was drawn from
  ([`this.py`](../src/adhocdocs/this.py)), and adds `at` where it can:

  | this | at |
  |---|---|
  | text selected in a page | the page file, the line and column, and `old_string`, a string that occurs exactly once in the file. An edit tool can use it as is. `exact: false` means it had to be widened to whole lines to be unique; `found: false` means the text isn't in the source as drawn. |
  | a quotation in a page (click it) | the reference ID, and the directive that places it (`::q{#id}`) |
  | rows of a list | their lines in the list file |
  | a room or cell of a map | the room and the map, as `view explore state` gives them |
  | a selection in a document | its locator, with the entity or date it names |

## The layers, by pane

| pane | this | around it, outward |
|---|---|---|
| page | `text` (with the text before and after it, as drawn) | `block` (its text, `under` its heading), the page (`source`) |
| document | `selection`, `marks`, or a `quotation` clicked in a page | the `document`, the pane it was `opened from` or `quoted in` |
| list | `rows` or the `row` at the cursor | the list (`source`, length) |
| map | the `cell` ("…") or `date` selected, else the `room` | the room, its `exits`, the map (path walked) |
| gallery | the `recipe` clicked, and what the report is `about` | the gallery's pane, or what was "this" before if it's shown in the chat |
| overview | the `suggestion` clicked (its words are `ask`), the `production` or `exhibits` clicked, else `overview` | the overview |
| files | the `file` clicked (its `path`) | the files pane |

The **window** is always the last layer: the other panes, with what each
shows.

## Finding drawn text in its source

A page is Markdown with directives, and the viewer draws it without the
markup. A text selection is sent with up to 80 characters before and after
it (a *text quote*, as in the W3C's TextQuoteSelector). Both the source
and the quote are compared with markup removed (`*`, `_`, backticks,
`#`, `>`, brackets, link targets, directives) and whitespace collapsed.
When the text occurs more than once, the context decides between them; if
the context ties, nothing is guessed. This needs nothing from the renderer,
so it keeps working when the page is rendered differently.

The text of a quotation comes from a document, not the page, so it is
picked by clicking it instead. That also opens its document; WebKit
doesn't start a text selection inside a link. That document's "this" is
then the quotation.

## The status line

When something is selected, the line at the bottom of the window names it:
*This: "a receipt signed by the buyer's" · ask Claude about "this"*. That
makes asking Claude about it the obvious next step, without copying and
pasting. The viewer has no button that copies a prompt or types one: what
is clicked is "this", and the user asks for it in their own words. That
goes for suggestions outside the overview too (a date's card, the issue
menu). One stays "this" until the user turns to a pane.

## Not yet

- Text selected in a list's or map's own prose (a note, a list's
  question) is reported as text, but without `at`: only pages are
  resolved into their source.
- Panes Claude opens with `view pane` (custom HTML) carry no `source`
  unless one is given.
- "This" across windows: it is the focused pane of the window the user
  last used.
- Commands that take "this" directly, such as `page ref add --at this` or
  `ann tag this`, instead of Claude passing the locator along.
