# dcim-platform

DCIM product built against the Datacenter Network Simulator (its device
plane). Go collector, FastAPI backend, React frontend, PostgreSQL +
TimescaleDB + Redis. Datastores run in Docker; backend, ingest worker,
collector and UI run in WSL from `~/spectraDCIM-platform` via `scripts/dev.sh`.

## Chart rulebook

Every chart in this product follows the forms and styling of the Assets
page. Reference implementations: `frontend/src/features/assets/{Charts,Trends}.tsx`,
`frontend/src/features/assets/components/{BarChart,Shapes}.tsx`,
`frontend/src/features/assets/assets.css`; `frontend/src/components/{TimeChart,Plot,Meter}.tsx`
with `frontend/src/index.css`; the range control `Seg` in
`frontend/src/components/estate.tsx` (`.seg` in `estate.css`). The alarm
trend (`frontend/src/features/home/AlarmTrend.tsx`) is the worked example
of a chart outside the Assets page built to these rules.

Pick the form from the question, reuse the component if one exists,
otherwise copy its CSS values verbatim. Never invent a new chart style.

### Shared rules

- Colour is tokens only, with NO exception: `var(--accent)` for a single
  series; `--ok`, `--warn`, `--critical` only when the hue IS the state;
  `--text-faint` for "absent"; `--border-strong` for "none recorded" or
  "later". The multi-series ramp is `--series-1..4` per theme, resolved at
  render by `useChartColors()` in `components/seriesColors.ts` - charts
  used to hold their own hex array, which is how they stayed on dark-theme
  values under the light palette. `scripts/validate_palette.js` reads those
  declarations and fails CI on a pair that collides; it is run by CI and by
  `npm run validate:palette`. This check is real now. It was cited here for
  months while the file did not exist, and the ramp it claimed to guarantee
  shipped `#3b82f6` against `#a855f7` - 0.6 CIEDE2000 apart to a
  deuteranope, i.e. one colour - in the two busiest slots.
- Hue is never the only channel. NO STROKE PATTERNS (operator's rule,
  2026-10-29): every series line is solid, `DASHES` is all `undefined`.
  The second channel is the line's NAME printed just past its end
  (`TimeChart` reserves a right gutter for the longest name; swatch +
  text with a surface-colour halo; names pushed apart when lines end at
  one value; none on a one-line chart, the caption names it): charts get
  read on dim wall panels, in greyscale runbooks and in photographs of
  screens pasted into tickets. A setpoint or a limit is a REFERENCE
  (`ChartGroup.reference`): thin, muted, solid, named, no colour slot.
  A plain dash stays the forecast's alone. FOUR series is the ramp's limit, and the
  rules already say to facet past three - no six-hue ramp survives all
  three dichromacies at a useful distance.
- One colour per chart unless the hue carries meaning. Never a hue per bar.
- The axis starts at zero for anything encoded by length (bars, columns).
  Lines may auto-range but must print the range (`lo–hi`) on the axis.
- Values are always printed, `font-variant-numeric: tabular-nums`,
  `--text-muted`. A bar shows rank; the figure is what gets quoted. On a
  column the value rides the column top via a bottom-anchored stack
  (`padding-top: 20px`, children `flex-shrink: 0`).
- Zero still gets a foot: `min-height: 2px` on columns, `min-width: 2px`
  on bars, or the row reads as missing rather than none.
- Labels: `.k` at 0.66rem `--text-faint`, nowrap with ellipsis. A tilt
  wrapper (`rotate(-45deg)`) only for long categorical labels. A vertical
  y-axis title (`writing-mode: vertical-rl; transform: rotate(180deg)`,
  0.7rem uppercase `--text-faint`) whenever the figures need naming.
- Hover uses `useHoverTip()`; tip content is `<b>label</b> value`. Line
  charts snap the crosshair to a real sample and never interpolate.
- SVGs carry `role="img"` and a sentence `aria-label`. A legend only when
  there is more than one series; swatch 9–10px, radius 2.
- Empty state is a `<p className="muted">` sentence that says why. One
  snapshot is a dot and a sentence, not a line. Loading is `.asset-skeleton`.
- A SWITCH that has to wait (a window, a range, a tab, a scope, a filter, a
  page) shows skeletons where the old figures were - tiles, rows, charts,
  captions - never the last question's numbers with an "updating" note
  (operator's rule, 2026-12-02). Use `components/Skeleton.tsx`:
  `useSwitching(query)` with `placeholderData: (prev) => prev`, and the
  `loading` prop on `PageHead`, `DataTable`, `TableFoot` and `TrendPanel`.
  Controls stay live. A background refresh of the same question shows nothing.
- Panel chrome is `.asset-panel`: 1px `--border`, `--radius`,
  `--bg-raised`, padding 14px 16px. Its `h3` is uppercase 0.86rem,
  letter-spacing .03em, `--text-muted`. A total floats right in
  `--text-faint` with a lowercase unit. The maximize glyph (`.asset-max`)
  sits top-right and `MaxModal` renders the same children, so there is one
  state. Every chart gets the glyph, including charts inside a sheet or a
  drawer: inline by default, big on demand, never a popup by default (a
  modal on a modal, and it kills side-by-side comparison). A chart drawn
  twice measures its own width in each place. While a modal is up, Escape
  is the modal's - overlays beneath check `maxOpen()` before closing.
- Filters. Dimension filters are `<select>`s in `.asset-panel-filters`
  (26px tall, 0.76rem, gap 6px, max-width 200px, "All …" as the first
  option; dependent lists follow their parent and a selection the narrowed
  data no longer holds is cleared, never shown empty). Range filters are
  the `Seg` segmented control (`.seg`: hairline-divided, 34px, 11px/600
  uppercase .09em, active cell `--bg-raised` with `inset 0 -2px 0
  var(--accent)`), keys `30D` `90D` `180D` `1Y`, placed on the title row
  right-aligned. A picked window is a fifth cell, `CUSTOM`, that reveals
  From and To `<input type="date">` fields (26px, 0.76rem) under the
  title row; typing a date selects it. Categorical facet filters (a
  severity, a detection method) are ALSO the segmented control, one strip
  per facet at 28px: an ALL cell first, pressed when nothing else is and
  the way to clear; the count inside each cell in faint ink; several
  cells in a strip combine as OR, strips as AND; a hue rides as an 8px
  dot inside the cell, never as the cell's colour. Never pill chips with
  a ring for pressed. Top-N limits are `.asset-chart-controls` buttons
  with `.is-current` in accent.
- A range or filter slices data already fetched wherever the response
  covers it; never refetch to switch a range.
- A chart never widens its container; a long range thins the bars. The
  bar row carries `min-width: 0; overflow: hidden` and its frame
  `contain: inline-size`, because nowrap labels stick out of thin
  columns and a chart inside a table cell grows the cell to its content.
- Dense charts decide what to hide from measured pixels per bar
  (ResizeObserver), not from bar count: values into the tooltip under
  ~34px a bar, every k-th date label so each keeps ~46px.

### Tables

Every table that can exceed a screen pages, and it pages with the one
pager: `frontend/src/components/Pagination.tsx` (styles `.asset-pager*` in
`index.css`, global). Born on the inventory table; never write another.
It gives, in this order: the range ("1–25 of 9,065 · page 1 of 363"), a
Rows-per-page select (25 / 50 / 100 / 200, 25 to start), a Go-to page
number field when there is more than one page, and first / previous / a
window of page numbers with gaps / next / last, the current page in the
accent. It is 1-based; the caller keeps `page`, `pageSize` and passes
`shown`, `total` and `hasNext`. It does not care whether pages come from
the server (offset-paged over a TOTAL order, so a page is stable between
fetches) or from a list already in hand (slice it). Inside a row's
expansion it is a shade smaller (`.sub-wrap .asset-pager`).

### Which form for which question

1. **Horizontal bar list** (`BarChart`): categoricals with long labels.
   Grid `label | track | value`; track 15px `--bg-inset` radius 3, fill
   accent; axis ticks 0, a nice midpoint, max; sorted descending unless
   `sorted={false}` for a sequence; Top 10/25/All with hidden rows summed
   as "and N others" in muted so the bars still add to the panel total;
   `of` makes a ratio bar that prints "628 / 664" against one shared
   denominator.
2. **Vertical columns** (`VColumns`, the histogram, the alarm trend):
   short-label sequences such as quarters, bands or dates. The order given
   is the order drawn. Height 150 (histogram 132; a full-width sheet may
   use 220), gap 8, bar radius `3 3 0 0`, `.v` 0.76rem with 1px bottom
   margin and line-height 1.1, `.k` 0.66rem with 5px top margin.
3. **Diverging columns** (`Diverging`): signed deltas. Up is accent, down is
   warn, the zero line is `1px solid var(--border-strong)`, one shared
   scale, height 140.
4. **Paired columns** (`Paired`): two series per bucket in accent and warn
   on one shared scale, legend above, bars 40% wide with a 2px gap,
   height 120.
5. **Trend line** (`TrendLine`): a daily snapshot series. SVG 260×90 with
   `preserveAspectRatio="none"`, line accent 2px, area accent at 0.12,
   end dot r3; the axis row reads `start | lo–hi | end · last value`. A
   single point renders as a large value and a "Recording since" sentence.
6. **Time series** (`TimeChart`): telemetry. 720×180, left pad 52. One
   chart per unit and never a second y-axis. The ramp in fixed order
   (`--series-1..4`: blue, vermillion, bluish green, reddish purple), all
   solid, each named at its end in a right gutter, no legend; facet rather
   than exceed three series. Rollup history carries a min-max envelope
   drawn as a band in the line's colour at 0.16, and the device's alarm
   episodes are bars under the axis; the frame reaches the window's
   latest episode even past the last bucket. Lines break across gaps longer than three buckets. Ticks
   10px mono, unit top-left, tooltip an SVG rect that flips left near the
   edge, time printed at the data's precision with no fake seconds.
7. **Analytics plot** (`Plot`): projections and PUE. Uncertainty band
   filled at 0.16 because a forecast without its band reads as a
   measurement; reference lines dashed `5 4` labelled at the right; the
   projected half dashed `6 4`; a single point becomes a dot; reference
   levels are included in the y-range so a capacity line is never off
   frame.
8. **Donut** (`Donut`): one part-to-whole only. 148px, ring 20, starts at
   12 o'clock, centre figure 1.35rem/600 with a sub-label, legend prints
   count and percent. Never a pie.
9. **Gauge** (`Gauge`): a bounded ratio with thresholds, such as
   utilisation. 190×108, bands ok → warn → critical at 0.6 / 0.85 / 1,
   quarter ticks inside the ring, value and "of max" underneath, label in
   muted.
10. **Meter** (`Meter`): a utilisation bar with an unknown state. A limit
    nobody recorded renders as a hatched track with the usage printed and
    no percentage, because "no limit recorded" is not 0%. Tones at 80/95.
11. **Stacked bar** (`.asset-stack`): a partition of one whole, 14px tall,
    `is-used` accent, `is-held` warn, `is-free` inset with an outline.

## Assistant (chat) rulebook

Every AI assistant surface in this product follows the incident page's.
Reference implementation: `frontend/src/features/assistant/AssistantPanel.tsx`
with `assistant.css`; its host, the drawer, is `Rail` in
`frontend/src/features/incidents/IncidentPage.tsx`. Adding the assistant to
another page (a device, an alarm, a room) means reusing that panel in that
drawer with the page's own subject, never a new chat style. The plan is
`docs/41-ai-assistant-plan.md`.

### Where it lives

- A drawer docked on the page's right edge, opened by an `Ask assistant`
  button that is the LAST action in the page header's row and carries the
  speech-bubble glyph (`ActionGlyph kind="ask"`). Pressed, the button wears
  the accent border. Never a tab beside other content, never a floating
  button, never a card in the page's column.
- Docked, it narrows the page (`body.has-assistant-drawer`, padding-right
  `--as-w`) and covers nothing, the top bar included. Below 1400px, where
  the page is one column, it is a sheet over the page with a scrim.
- 420px by default; its left edge drags from 360 to 720 (arrow keys on the
  grip, double-click resets) and the width is kept in `localStorage`. Open
  or closed is kept per tab in `sessionStorage`. Escape and `Close` shut it,
  unless a modal is open on top - that Escape is the modal's.
- The pointer is in screen pixels and widths are CSS pixels: go through
  `lib/zoom` `toCss`.

### What it looks like

- Two sides (operator's rule, 2026-12-01): the reader's question at the
  RIGHT, the assistant's answer from the LEFT. The question sits in one
  quiet box (`--bg-inset`, 1px `--border`, at most 86% wide, its
  bottom-right corner squared). The answer is plain text with no box, at
  up to 96% of the width, because it is what gets read and quoted. No
  avatars. Above each, who and when in 11.5px `--text-faint`; the
  assistant's name carries a 7px accent dot, hollow for an answer that was
  not shown. Both 13px/1.55.
- Tokens only, as everywhere. Accent marks the assistant and what opens;
  `--ok`, `--warn`, `--critical` only on an action card's outcome.
- The head: `ASSISTANT` in the panel-heading style with its tools on the
  same line, and under them, full width with an ellipsis, what the
  conversation is about (the incident's title).
- A tool is a glyph and its word (`.as-tool`: 26px, 12px, quiet until
  hovered). Only the two votes and the send button are glyph-only, with
  `aria-label` and `title`. Glyphs are the 16-unit grid at 1.4 stroke, drawn at 14px.

### What it has, in this order

1. **Head tools**: `Copy all` (the whole conversation as plain text, for a
   handover or a ticket), `New`, `Close`. The first two only once there is
   something to copy or replace.
2. **Empty state**: one sentence on what it answers from, then `START WITH`
   and a list of whole-row questions, each with a second line saying what
   comes back. Chosen by the subject's state (open or resolved). At the top
   of the thread, never floating above the input.
3. **Answer**: text with each cited id as an inline chip named on hover,
   and one that can be opened opens. What could not be confirmed sits in
   its own dashed box under `NOT CONFIRMED`. A suggested action is a card
   (`ProposalCard`) under the answer, never chat text.
4. **Under each answer**: `N sources` (toggles rows of id and name; a row
   that can be opened is a button), `Copy`, and the two votes at the right.
5. **Ask next**: under the latest answer only, up to three questions not
   yet asked, as outlined chips.
6. **Waiting**: what is happening, the seconds, and a 2px moving bar;
   still under `prefers-reduced-motion`.
7. **Latest**: a pill at the bottom of the thread when the reader has
   scrolled up; new messages do not drag them down.
8. **Composer**: one bordered box that takes the focus ring - a textarea
   that grows to 132px and, at its right, a 28px send button that is the
   up-arrow glyph alone (`aria-label="Ask"`). No hint line and no word on
   the button (operator's rule, 2026-12-01). Enter asks, Shift+Enter
   breaks the line, Up in an empty box brings back the last question.
   "N questions left in this conversation" appears under the box for the
   last three only. It takes focus when the drawer opens.

### What it never shows

- The model's name, where data is sent, seconds, tokens or lookup counts.
  Those are an administrator's, in Settings > AI providers. The words on
  screen say "the assistant", never "the model".
- An action that runs without a card and a click. Equipment actions also
  need the device's name typed.

### Mechanics worth keeping

- Copy goes through the panel's `copyText`: the async clipboard does not
  exist on a LAN address, so it falls back to `execCommand`.
- The thread scrolls inside the drawer; the page behind keeps its own
  scroll. Charts on the page redraw at the narrower width (`TimeChart fit`).
- Develop and verify against a stand-in model. The provider in use may be a
  metered or free-tier key; real calls need a reason.
