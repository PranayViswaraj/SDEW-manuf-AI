# ManufAI — How the AI Drawing Reader Works (two-agent feature extraction)

This brief describes the AI drawing reader in ManufAI, the SDEW lathe app. It covers how the
Claude API is called, how a drawing is prepared and analysed, and how the two agents work
together to extract features precisely. You can use it to explain the system, to brief another
engineer or AI, or to rebuild it.

---

## 1. Purpose

A customer drawing arrives as a PDF. It is usually a TAFE drawing in millimetres, BS/ISO
practice, and often a scan with no text layer. ManufAI turns it into a **feature table**: the
header, the OD steps, tapers, chamfers, fillets, bores, grooves, threads, face grooves and so on.
A deterministic generator then turns that table into a FANUC 0i-TF lathe program.

The AI's only job is reading the drawing. It never writes G-code. It only **suggests** values,
and an engineer confirms every value before a program can be made. The guiding rule throughout
is: **a wrong number is worse than a missing one; never guess.**

---

## 2. The pipeline at a glance

```
PDF upload
   │
   ▼
[1] Image preparation   — whole sheet + zoomed tiles at full model resolution
   │                      + numbers found in the PDF text layer (if any)
   ▼
[2] AGENT 1: Extractor  — reads the drawing into the full JSON table
   │                      (header, features, 3D shape, callout inventory, point contour)
   ▼
[3] Program check       — code compares the callouts, balloon numbers 1..N, text-layer
   │                      numbers and contour against the table → list of gaps
   ▼
[4] AGENT 2: Verifier   — checks EVERY value against the drawing, writes a corrected table,
   │                      makes its OWN callout inventory, answers each gap
   ▼
[5] Program check again — if something is still provably open → ONE more Verifier round
   │                      (at most 2 verification rounds in total)
   ▼
[6] Reconcile           — keep only values the last Verifier round accepted or corrected;
   │                      they become "AI suggestion" cells, never confirmed values
   ▼
[7] Engineer            — reviews the evidence, ticks every value, answers the questions
   │
   ▼
Deterministic G-code generator (no AI)
```

---

## 3. How the API is called

Both agents use the same request shape (`server/app/ai/claude_reader.py`, `_request`):

| Setting | Value | Why |
|---|---|---|
| Model | `claude-sonnet-5-5` by default; Opus 5.5 is available with the "Read with Opus" button | Sonnet at high effort is accurate at about half of Opus's price |
| Effort | `xhigh` (`output_config.effort`) | Careful reading of dense sheets. `max` is avoided: it once spent all of its tokens thinking and never wrote the answer |
| Thinking | `{"type": "adaptive"}` | The model decides how long to think about each part of the sheet |
| Output | `output_config.format = json_schema` (strict) | The answer is always valid JSON in the exact table format |
| max_tokens | 128,000 | Thinking and the answer together |
| Streaming | yes | Long reads would otherwise time out |
| Prompt caching | `cache_control: ephemeral` on the last drawing block | The Verifier resends the same drawing, and the cached copy costs about 1/20 of the price |
| Fallback | `fallbacks: "default"` (server-side fallback beta) | A declined request falls back on the server side |

**Error handling**
- **Answer cut off** (`stop_reason = max_tokens`): retried once at the next lower effort
  (xhigh → high → medium).
- **Refusal:** the engineer enters the values by hand.
- **Network, authentication or rate-limit error:** a plain message is shown and the engineer
  enters the values by hand.
- **Workspace usage limit reached:** a message says to raise the limit in the Anthropic Console
  or wait.

**Where it runs**
- **Hosted site (GitHub Pages):** the whole server runs inside the browser on Pyodide. The
  browser calls `api.anthropic.com` itself with the user's own API key. The key is stored only
  in that browser's localStorage, is held only by the JavaScript side, and is never in the code,
  the database or GitHub. PDF.js renders the tiles.
- **Local server:** the official `anthropic` Python SDK, with the key in `.env`. pypdfium2
  renders the tiles.

Both use the same prompts, schemas, tiles and checks.

**Cost and time** (measured on drawing Wo-1047):

| Model | Effort | Time | Cost |
|---|---|---|---|
| Sonnet | xhigh | ~7 min | ~$0.82 |
| Sonnet | high | ~3 min | ~$0.43 |
| Opus | high | ~10 min | ~$1.76 |

The token usage and the cost are shown to the engineer after each read.

---

## 4. Image preparation (precision starts here)

A scanned A3 sheet sent as one image is read at about 150 dpi. At that resolution a 0.2
superscript, a stacked tolerance or a chamfer size is a handful of pixels, and it gets misread
or missed. So each page (up to 3) is sent as:

1. **The whole sheet** at a 1568 px long edge. It is used only for the layout, the views and
   the title block.
2. **Zoomed tiles** at the model's full resolution of 2576 px (long edge):
   - a 2×2 grid for A4 to A3 sheets, and 3×2 for A2 and larger;
   - neighbouring tiles overlap by 8%, so no callout is cut in half;
   - each tile is labelled (top-left, top-right, …);
   - images are sent as greyscale PNG, or as JPEG at quality 85 when a noisy scan would be too
     large.
3. **The PDF itself**, only when it adds something: a CAD drawing with a text layer, or when no
   tiles could be made.
4. **The text-layer numbers.** These are unreliable as values: Ø is read as 0, 6g as 69, and
   stacked tolerances are lost. But they reliably show *that* a number is printed on the sheet,
   so each one must later be accounted for.

The agents are told to read every number from the tiles and to use the whole sheet only for
orientation.

---

## 5. Agent 1 — the Extractor

**Role:** a senior CNC turning engineer reading a drawing for a FANUC lathe shop. It works
through a fixed order of steps and thinks before writing the JSON.

1. **Identify the drawing:**
   - reads the title block: drawing number, part name, material, heat treatment, issue, scale,
     sheet, notes;
   - classifies the drawing as a turned part, an assembly, a tube or pipe bend, sheet metal, a
     casting or forging, or other;
   - if it is not a single turned part, sets `not_lathe` and stops.
2. **Views and scale:**
   - lists the views: main, sections, details with their own scale, end views, isometric;
   - finds the axis and works out which end is which;
   - reads dashed hidden lines as internal features;
   - never takes a dimension from the pictorial view.
3. **3D shape analysis (before reading any number):**
   - describes the solid from the isometric view: the body, both ends, and every hole, flat,
     slot or saddle cut;
   - finds each of those in the dimensioned views, and checks the reverse direction too;
   - treats every DETAIL view as a feature;
   - writes `shape_3d`: a summary, the envelope (largest diameter and length), both ends, a list
     of non-turned features, and `solid`, which gives the non-turned features as exact geometry
     for the 3D model.
4. **General tolerances:** reads the drawing's own tolerance tables (dimensional, radii and
   chamfers, angular, N-grade finishes). An untoleranced dimension takes the general tolerance
   for its band, and the source says which band.
5. **Every dimension, with where it is:**
   - records the value, the tolerance exactly as written, the view and what it measures;
   - applies the conventions: Ø, reference dimensions in parentheses, TYP and 2 PLACES, chamfer
     notation, threads with pitch and class, grooves versus bore grooves;
   - puts GD&T, finish symbols, heat treatment and plating in `not_in_table`, so nothing is
     dropped.
6. **Callout inventory (nothing may be missed):**
   - lists every callout tile by tile, with its text, its inspection **balloon number**, the
     view, the tile it is in, and `accounted_for` (the exact table path it went to, or why it
     isn't in the table);
   - the balloon numbers must run from 1 to N with no gaps.
7. **Clamping order and profile:**
   - starts from the end with the smaller diameters, so the OD steps grow towards the chuck;
   - adds a `flip` when both ends are large;
   - gives each step its *own* length (chain and baseline dimensions are converted);
   - a taper is one `taper` row;
   - a corner (chamfer, radius or cone) comes right *before* its step, and a fillet right
     *after* the step it rounds;
   - a face groove goes in the clamping of the face it is cut in;
   - checks that the step lengths add up to the overall length.
8. **Point contour (a second, independent description):**
   - walks the outer and inner outline from the front face and gives every corner as a point
     (z in mm from the front face, diameter, line or arc, evidence), to 3 decimals;
   - the program compares this contour with the feature table to within **0.02 mm**.
9. **Self-check:** the arithmetic adds up, nothing is scaled, and anything unclear gets `v`
   null and a question for the engineer. `bar_diameter` is almost never on a drawing, so it is
   null.
10. **Feature list:** every feature in plain words with its key size, in machining order. This
    is what the engineer reads first.

**Value format:** every value is `{v, evidence, confidence, source}`. For example:
`{"v": 22.22, "evidence": "SECTION A-A, Ø22.22 ±0.1 on the spigot", "confidence": 0.95,
"source": "drawing"}`.

---

## 6. The program's completeness check (between the agents)

This is plain code, not AI (`completeness()` in `claude_reader.py`). It compares:

- the **callouts** with their `accounted_for` paths: does every callout point to something
  real?
- the **balloon numbers** 1..N: is any number missing?
- the **two agents' inventories** (after round 1): did one agent see a callout the other did
  not?
- the **text-layer numbers**: is any number printed on the sheet that no agent accounted for?
- the **point contour against the feature table**: do they describe the same part to within
  0.02 mm?
- the **solid**: are any non-turned features incomplete?

Every gap is written into the Verifier's message as
"COMPLETENESS CHECK by the program. Account for EACH item below on the drawing."

---

## 7. Agent 2 — the Verifier

**Role:** the checking engineer. Its job is to **find the Extractor's mistakes, not to agree
with it.** It treats the Extractor's JSON as a claim to test, value by value, against the
drawing itself.

For **every** header value and feature field it:
1. finds the value on the drawing itself *before* looking at the claimed value;
2. compares the value, the tolerance and the meaning (diameter or radius, own length or
   cumulative, depth to the full diameter or to the drill point);
3. gives a verdict:
   - **ok**;
   - **wrong**, with the corrected value and the evidence;
   - **unsupported**, when nothing on the drawing backs the value; it is removed;
   - **unclear**; the value becomes null and a question is written for the engineer.

**Completeness (its most important check):**
- it builds its own callout inventory from the drawing, tile by tile;
- it compares that inventory with the Extractor's and settles every difference on the drawing;
- it accounts for every gap the program listed;
- it checks that every balloon number from 1 to N is present;
- it checks the point contour against the dimensions and fixes whichever of the contour or the
  table is wrong.

**Whole-table checks:**
- the classification;
- the clamping order and flip;
- the feature order: a corner right before its step, never two corners in a row;
- tapers written as single rows;
- step lengths adding up to the overall length;
- bores fitting inside the part;
- every tolerance matching the drawing or its general tolerance band;
- nothing lost: GD&T, finishes, heat treatment and notes are in `not_in_table`;
- nothing guessed or scaled;
- the 3D shape checked against its own look at the isometric view, including every detail
  view and face groove;
- the feature list being complete.

**Output:**
- `verdict` (accept, corrected or needs_engineer);
- `corrected`: the full corrected table, sent as JSON text to keep the compiled output grammar
  within the API's size limit;
- its own `callouts`;
- one `checks` entry for every value, giving the path, the claimed value, the verdict, the
  correct value and the evidence;
- `questions_for_engineer`.

**Second round:** the program runs the completeness check again. A second Verifier round runs
only when something is still **provably open**: a callout or balloon that isn't accounted for,
a callout the Verifier lost, or a contour that disagrees with the table. The Verifier's
corrections on their own do not trigger a second round, because re-checking them was the most
expensive call and rarely changed a value. There are never more than **2** verification rounds.

---

## 8. Reconcile — what reaches the table

`reconcile()` maps the last Verifier round's corrected table into ManufAI's feature table:

- **Kept:** only values whose verdict is **ok** or **wrong** (the latter with the Verifier's
  correction).
- **Dropped and listed:**
  - values marked **unsupported** or **unclear**;
  - values the Verifier did not check at all.
- **Flagged for a careful look:** values with confidence below **0.7**.
- **Where kept values go:** into the **`ai`** cell only. `value` and `confirmed` stay empty, and
  the engineer must tick every value (safety rule 3).
- **Also kept:** the evidence for each value, the drawing number and issue, the general
  tolerances, `not_in_table`, the point contour, the 3D solid, the feature list and all open
  questions.
- **Shown on the page:**
  - what each agent did, live;
  - the counts of ok, wrong, unsupported and unclear;
  - the number of verification rounds;
  - the cost.

---

## 9. Why this gives precise extraction

| Risk | Countermeasure |
|---|---|
| Small text misread | Zoomed tiles at 2576 px; numbers read from the tiles only |
| Callout cut at a tile edge | Tiles overlap by 8% |
| Unreliable PDF text layer | Used only as a "this number exists" list, never for values |
| A feature missed | Callout inventory, balloon numbers 1..N, the text-layer cross-check, and two independent inventories compared |
| A confident wrong value | An independent Verifier that finds each value itself before looking at the claim |
| Arithmetic errors in lengths | A point contour compared with the table to 0.02 mm; step lengths must add up |
| Wrong 3D shape | An isometric-first shape analysis, checked again by the Verifier |
| Guessing | `v` null and a question instead; unsupported or unclear values are dropped |
| AI error reaching the machine | AI values are suggestions only; the engineer confirms each one; the G-code comes from a deterministic generator, then simulator checks |

---

## 10. Where it lives in the code

| File | What it does |
|---|---|
| `server/app/ai/prompts.py` | Both system prompts and the strict JSON schemas |
| `server/app/ai/claude_reader.py` | API requests, the agent pipeline, completeness checks, reconcile, cost |
| `server/app/ai/drawing_images.py` | Whole sheet, zoomed tiles, text-layer numbers |
| `server/app/ai/browser_reader.py` + `web/src/browser-server/anthropic.ts` | The in-browser version (user's key, PDF.js tiles) |
| `server/app/ai/solid.py` | Parses the non-turned 3D geometry |
| `server/app/ai/evaluate.py` | Scores reads against the hand-checked drawings |
| `docs/ai-drawing-extraction-prompts.md` | Prompt reference (kept in step with `prompts.py`) |
