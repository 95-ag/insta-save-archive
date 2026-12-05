# Insta-Save

Turn your Instagram saves into a searchable, organized Notion database — each post with a
**title, summary, and tags**, so you never need to re-open the original.

> **Status:** the one-call orchestrator (`isa run --mode first-time|incremental`) is live —
> a full clean run through every stage, resumable and crash-safe via Notion state, with a full unit suite.

## Contents

**Get started**
- [What it is](#what-it-is) — what Insta-Save does, in plain terms
- [Quickstart](#quickstart) — install and run

**Reference**
- [How it works](#how-it-works) — the pipeline and status flow
- [Setup](#setup) · [Configuration](#configuration) · [Running](#running) · [Backends](#backends)
- [Calibration](#calibration) · [The enrich loop](#the-enrich-loop-session-backends) · [Tier 2 — destinations](#tier-2--destinations-optional) · [Distribute](#distribute-optional) · [Recipe](#recipe-optional) · [Intelligence Database](#intelligence-database-optional)
- [Failures, guardrails, backup](#failures-guardrails-backup) · [Reprocessing](#reprocessing) · [Troubleshooting](#troubleshooting)
- [Requirements](#requirements) · [Repo layout](#repo-layout)

---

## What it is

You save a lot on Instagram and never look at it again. Insta-Save fixes that. It pulls in
everything you've saved and turns it into a tidy, searchable **Notion database** — one row per
post, each with a clear **title, short summary, and tags** — so you can actually find what you
saved.

It doesn't just copy the caption. For each post it looks at what's *inside*: it transcribes the
speech in Reels and reads the text on slide images, then has an AI write the title, summary, and
tags from what the post actually contains. The payoff — you rarely need to open the original post
again.

```mermaid
flowchart LR
    A[Your Instagram<br/>saves] --> B[Read the content<br/>speech · slide text] --> C[AI writes title,<br/>summary & tags] --> D[(Your Notion<br/>database)]
```

You point it at your Notion database once, tell it which saved collections you care about, and run
it. It works through them group by group and writes to Notion as it goes — and if it's ever
interrupted, it picks up right where it left off.

**Two ways to run it:** a **first-time** pass over your whole archive, and an **incremental** pass
you run later to pick up just the new saves. The [Quickstart](#quickstart) gets you going in a few
commands; everything past the divider is reference you only reach for when you need it.

## Quickstart

```bash
# 1. Install
python -m venv .venv && source .venv/bin/activate
pip install -e .
playwright install chromium
sudo apt install ffmpeg              # transcript/OCR media handling

# 2. Configure — Notion token/database ID, IG username (see Setup)
cp .env.example .env
cp config/run.example.json config/run.json

# 3. Discover collections + set group / order / extract (interactive, first time)
isa discover

# 4. First-time bulk run (group-by-group, with calibration)
isa run --mode first-time

# 5. Later — pick up new saves
isa run --mode incremental --fresh

# Anytime
isa status     # per-group counts, failures, what's left
isa backup     # snapshot Notion to JSON
```

---

*Everything below is reference — configuration, the full command surface, and operating recipes.
Jump to what you need via the [Contents](#contents) above.*

## How it works

Notion holds the state. Each post has a `status`, and a run reads that status, does the next step,
and writes it back — there's no separate queue or database. That's why a run is always resumable:
re-running only picks up items that still need work.

```mermaid
flowchart LR
    A[Imported] -->|extract=yes| B[Queued] -->|extract| C[Extracted]
    A -->|extract=no| D[deterministic]
    C -->|"enrich · vocab locked by calibrate"| E[Tagged]
    D --> E
    E -->|"route · optional"| F[Routed]
    F -->|"distribute · attended, optional"| G[Distributed]
    style D fill:#eee,stroke:#999
```

- **Extract-path** items (collections you mark `extract=yes`) get transcript/OCR, then LLM enrichment.
- **Deterministic** items (`extract=no`) are tagged straight from their collection — no transcript, no LLM.
- **Calibrate** is a one-time human gate per group that locks its tag vocabulary before enrich runs.
- **Distribute** (attended-only, not part of `isa run`) files a `Routed` item into its
  Knowledge-DB page (an entry, or a one-line pointer for thin items) — see [Distribute](#distribute-optional).

`isa run` handles discovery and import, then a **sequencer** drives each group through the
remaining steps one action at a time. `--fresh` (incremental mode) forces a re-crawl to catch new
posts. The full internal design lives in `.claude/docs/ARCHITECTURE.md`.

## Setup

**Notion:** create a full-page database, create an integration (Settings → Integrations),
connect it to the database, then copy the integration secret and the 32-char database ID from
the URL. Schema properties are created automatically on first write.

**`.env`** (secrets — never committed):

| Variable | Meaning |
|---|---|
| `NOTION_TOKEN` | Notion integration secret |
| `NOTION_DATABASE_ID` | 32-char database ID |
| `IG_USERNAME` | Instagram handle (no `@`) |
| `ANTHROPIC_API_KEY` | only for the `api` enrich backend |
| `OLLAMA_BASE_URL` | only for `local` (default `http://localhost:11434`) |
| `DATA_DIR` | optional; durable app data — crawl snapshots, slide images, backups (default `data`). `TMP_DIR` is staging only and safe to wipe |
| `ENRICH_VERSION` | optional; overrides the default enrich prompt version (`v2.1-enrich`) |
| `NOTION_TOPICS_DATABASE_ID` | the topic pages database id — only for `distribute` |
| `DISTRIBUTE_VERSION` | optional; overrides the default distribute prompt version (`v3.0-distribute`) |
| `NOTION_RECIPE_DATABASE_ID` | the recipe DB id — only for `recipe` |
| `NOTION_GROCERY_DATABASE_ID` | the grocery DB id — only for `recipe`, to link ingredients |
| `RECIPE_VERSION` | optional; overrides the default recipe prompt version (`v1.0-recipe`) |
| `NOTION_RESEARCH_DATABASE_ID` | the Intelligence Database id — only for `intel` |
| `RESEARCH_VERSION` | optional; overrides the default intel prompt version (`v1.3-intel`) |
| `KB_USER_BLOCKS` | optional; the user-block guard file `distribute` requires (default `data/kb-user-blocks.json`) — see [Distribute](#distribute-optional) |

## Configuration

All config files live in `config/`. Private ones are gitignored.

To customise a model prompt, copy the shipped file from `prompts/` into `config/prompts/` under the same filename and edit it. A file there replaces the shipped prompt of that name; with no copy the shipped prompt is used. `config/prompts/` is gitignored.

### `run.json` — how a run behaves *(committed example: `run.example.json`)*

```json
{
  "mode": "first-time",
  "ordering": "collections.json",
  "enrich": { "backend": "claude-p", "model": "claude-sonnet", "effort": "medium" },
  "extract": {
    "transcript": { "model": "small", "vad": true },
    "ocr": { "mode": "rapidocr" }
  },
  "batch": { "max_items": 15, "max_char_budget": 80000, "max_image_tokens": 120000 },
  "guardrails": { "max_items_per_run": null, "max_spend_usd": null },
  "route": { "batch_size": 25 },
  "distribute": { "refuse_pages": ["Personal Notes"], "widen_tables": [] }
}
```

- **`enrich.backend`** — `claude-p | api | local | cowork | claude-code`. **`model`/`effort`** — effort maps to thinking budget (`api`), model size (`local`), advisory (sessions).
- **`extract.transcript`** — `model`: `base | small | distil-large-v3`; `vad`: Silero voice-activity filter (recommended on).
- **`extract.ocr.mode`** — `none | rapidocr`. RapidOCR runs on every carousel/post slide (images persisted to `data/slides/<shortcode>/` for the vision enrich lane) and on sampled reel frames (ephemeral).
- **`batch.max_image_tokens`** — cap on total estimated image tokens per vision-lane batch (≈ 1600 tokens/slide); vision lane only. Text lane uses `max_char_budget`.
- **`guardrails`** — hard caps; a run stops before exceeding them. Set `max_spend_usd` for the `api` backend.
- **`route`** — `batch_size` (items per boundary-check call, default 25), `model` (defaults to distribute's). The check itself is the `--boundary-check` flag (see [Boundary check](#routesjson--optional-routing-committed-example)); an old `boundary_check` key here is ignored with a warning.
- **`distribute`** — `backend` (default `claude-p`), `model` (default `claude-sonnet`), `refuse_pages` (pages holding only your own material; nothing is filed into them), `widen_tables` (block ids of your tables a table pass may add columns to).
- **`recipe`**, **`intel`** — `backend` / `model` for those stages; an absent key uses distribute's.

### `collections.json` — groups + grouping + extract *(private, gitignored)*

```json
{
  "groups": ["Hustling", "Biz", "Creative", "Content", "Lifestyle", "uncategorized"],
  "collections": {
    "Web Projects":     { "group": "Hustling",  "extract": true },
    "Site Notes":       { "group": "Hustling",  "extract": true },
    "Ceramics":         { "group": "Lifestyle", "extract": false }
  }
}
```

- **`groups`** — ordered list; processing runs in this order. You order ~6 groups, not every folder. Group names live here (private), never in committed code.
- **`group`** / **`extract`** — which group a collection belongs to; `true` → transcript/OCR + LLM enrich, `false` → deterministic branch (tag from collection, title from caption/author).
- A cross-group item is enriched at its **last** `extract=yes` group in `groups` order. Items in no named collection fall into `uncategorized` (processed last).

Generate/refresh with `isa discover` (interactive first run; smart-merge afterwards — only prompts for new/removed collections, preserves annotations).

### `tags.json` — tag vocabulary *(private, gitignored)*

Per-group + cross-group tags with one-line definitions. Built during **calibration**, not by hand.

```json
{
  "content_type": { "tool": "a thing to use", "explainer": "how it works" },
  "groups":  { "Hustling": { "seo": "search ranking & visibility" } },
  "cross_group": { "ai": "AI applied in a non-eng domain" }
}
```

Enrichment also names one **primary topic** per item — the single topic, drawn from that item's own
`topics`, naming what the item is mainly about. It must be one of the item's own topics; if the
model's answer doesn't validate, `primary_topic` is left empty rather than guessed. It exists to
help routing (below) decide an item whose tags point at more than one page.

### `routes.json` — optional routing *(committed example)*

```json
{
  "by_primary_topic": { "topic-a": "TopicTargetDB" },
  "by_tag": [["tag-a", "ExampleTargetDB"], ["tag-b", "OtherTargetDB"]],
  "by_collection": { "Example Collection A": "LearningDB" },
  "by_group": { "GroupTwo": "MarketDB" }
}
```

Maps an item to a `route_target`, first match wins:

1. **The item's primary topic** — looked up in `by_primary_topic`, then as a tag in `by_tag`.
2. **`by_tag`** — an ordered list; the highest-listed tag the item carries wins, whatever order
   the item's own tags are in.
3. **`by_collection`**, then **`by_group`** — the defaults.

The primary topic goes first because it reflects what *this* item is about: a static priority
list always resolves a tag combination to the same page, whichever item carries it. Keep a topic
in `by_primary_topic` rather than `by_tag` when it should route only the items *about* it — as a
`by_tag` rule it would also sweep in every item that merely carries the tag. Omit or empty
`routes.json` to leave items at `Tagged`.

Routing only evaluates items still at `Tagged` — editing `routes.json` doesn't retroactively move
items already `Routed`. To re-evaluate those against the current file:

```bash
isa run --stage route --reroute             # re-evaluate Routed items, write changes
isa run --stage route --reroute --dry-run   # preview before/after counts, write nothing
```

**Boundary check (optional, a flag).** `isa run --stage route [--reroute] --boundary-check` asks a
model, in batches of `batch_size` (default 25), whether the page the tags propose actually owns each
item by its live `Boundary` text, moving it to the page that does (or leaving it `Tagged` when none
does). Run it with `--dry-run` first: the dry run calls the model, prints each item it would move with
the model's reason, writes nothing to Notion and saves its decisions to
`data/route-eval/boundary-decisions.json`. The live run (the same command without `--dry-run`) never
calls the model — it writes exactly those saved moves, and refuses when there is no saved dry run, when
its `--reroute` / `--group` / `--source-id` / `--limit` differ from the dry run's, or when it selects an
item the dry run never decided. A live run with no failure deletes the file, so each dry run is applied
once. Only the CLI runs the check: a sequencer `isa run` never does. `isa run --stage route
--build-key` freezes the hand-placement answer key and `--evaluate` scores the check against it; neither
writes to Notion.

`--group <name>` selects items by the group they are enriched under (not by every collection they
sit in), falling back to the collections' group for items that went the deterministic branch.
`--source-id <id>` routes exactly one item, whatever its collections — the way to reach an item that
has none.

`--reroute` only touches items still `Routed` — `Distributed`/`Misrouted` items (already folded in
or flagged) are never re-evaluated. `route_target` is rewritten only when it actually changes; an
item whose route resolves to none returns to `Tagged` with `route_target` cleared. `--reroute`
prints a breakdown, in both a dry-run and a live run, of how many of the rerouted items'
destinations were actually changed by the item's primary topic — as opposed to plain
tag/collection/group order — counted only when the primary topic's target differs from what order
alone would have picked; a plain `route` run prints the same breakdown once at least one item
routes.

## Running

```bash
isa discover                  # surface collections + links; configure / diff
isa run --mode first-time     # bulk: per group → extract → calibrate → enrich
isa run --mode incremental    # delta: new saves only, reuse locked vocab
isa run --stage extract       # run a single stage
isa status                    # per-group counts: imported/extracted/tagged/failed/left
isa backup [--restore-check]  # snapshot Notion to JSON (+ optional restore test)
```

**Flag reference (allowed values):**
```
isa run   --mode  {first-time | incremental}        # default: incremental
          --stage {discover | ingest | select | extract | calibrate | enrich | deterministic | route | distribute | recipe | intel}
          --group <name>        # restrict to one group (e.g. calibrate a single group)
          --limit <N>           # cap items processed this run
          --lane  {text | vision}   # enrich only: limit to one lane (text=Reels/IGTV, vision=Carousels/Posts); omitted = drain text, then vision when the backend can see images
          --target <page name>  # distribute only: the Knowledge-DB page to fold/rebuild
          --reextract           # re-run extract on already-Extracted items
          --retry-failed        # reprocess items currently in Failed
          --fresh               # force a current re-crawl (incremental mode)
          --apply               # apply a staged result: enrich (session backends) results.json, a reviewed distribute proposal, staged recipe rows, or staged intel replies
          --rebuild             # distribute only: remove ISA's entries from a page, keep your text, reset its items to Routed; mutually exclusive with --apply and --tables
          --tables              # distribute only: run just the table pass on --target
          --source-id <id>      # route: route this one item (e.g. a collection-less item); intel: limit to these ids, comma-separated
          --build-key           # route only: freeze the boundary-check answer key from live Notion (read-only)
          --evaluate            # route only: score the boundary check against the answer key (writes only a report)
          --setup               # intel: one-off Intelligence Database schema setup (distribute, recipe: contract, Tasks 16-17)
          --accept-possible <ids>  # intel --apply: merge these saves' possible matches into your rows
          --reroute             # route only: re-evaluate already-Routed items against the current routes.json
          --boundary-check      # route only: check each item against the pages' Boundary (--dry-run saves the moves, the live run replays them)
          --retag               # enrich only, needs --group: requeue items tagged under an older enrich version
          --yes                 # distribute/recipe/intel --apply, distribute --rebuild, intel --setup: skip the confirmation prompt
          --dry-run             # compute the plan, no writes (route --reroute: prints before/after counts, split by primary-topic vs order)
isa status --retry-failed       # requeue Failed items to their inferred prior status
```
Omit `--stage` to run the whole mode end-to-end. **Preflight** runs before any run (backend
reachable, Notion credentials present, engines importable) and fails fast with a clear message.

**First-time order per group:** `extract` → `calibrate` (lock vocab) → `enrich` → spot-check → next group.
**Incremental** runs the same stages on the new delta only, with no calibration (vocab already locked).

## Backends

Choose how LLM enrichment runs — set once in `run.json`; the pipeline works with any:

| Backend | What it is | Automated | Vision | Cost |
|---|---|---|---|---|
| `claude-p` | headless `claude -p` subprocess (**default**) | yes | yes | Claude Max, no API key |
| `api` | Anthropic API | yes | yes | per-token |
| `local` | Ollama, on your machine | yes | – | free |
| `cowork` | a self-paced Claude Cowork loop | semi | yes | subscription |
| `claude-code` | a Claude Code session | semi | yes | subscription |

Extraction (transcript/OCR) always runs locally. Carousel/Post slide images are persisted and
fed to a separate vision enrich lane; Reels stay text-only. `semi`-automated backends are
agent-filled: a session writes `results.json`, then `isa run --stage enrich --apply` applies it.

## Calibration

Tagging accuracy is front-loaded here so the full run needs little correction.

1. `isa run --stage calibrate --group "<Group>"` samples the group's `extract=yes` collections'
   items and the backend **proposes** a candidate vocab.
2. Review via the interactive gate — accept, edit topic-by-topic, or open the draft/whole file in `$EDITOR`.
3. Preview the diff and **lock** it (guarded by an explicit discard-confirmation step).
4. The sequencer immediately re-plans that group into `enrich`.

Cross-group items receive the **union** of their groups' vocab and are enriched once, when the **last** of their groups runs.

## The enrich loop (session backends)

For `claude-code` / `cowork`, enrichment runs as a review-friendly loop. All state lives in
Notion + `tmp/enrich/`, so it is **crash-resumable and compaction-safe**. Enrich runs **two
modality lanes per group** — drain text first, then vision:

**Text lane** (`--lane text`, default) — Reels/IGTV, text-only prompt:
1. `isa run --stage enrich --lane text` prepares the next batch → `tmp/enrich/prompt.txt`.
2. The session reads the prompt, writes `tmp/enrich/results.json`.
3. Results are applied to Notion (`Tagged`); repeat until drained.

**Vision lane** (`--lane vision`) — Carousels/Posts; prompt lists slide image paths to `Read`:
1. `isa run --stage enrich --lane vision` prepares the batch → prompt with `IMAGES:` blocks (absolute slide paths).
2. The session reads the prompt + each image, writes `results.json`.
3. Applied to Notion; repeat until drained.

In **Cowork**, one kickoff message per lane drives the loop; if the session dies, restart and
Notion status resumes exactly where it left off. `claude-p`/`local`/`api` do steps 1–3 automatically.
One call drains the group's text lane, then its vision lane when the backend can see images;
`--lane` limits it to one. The session backends take one lane per call (`text` when `--lane` is omitted).

## Tier 2 — destinations (optional)

Everything above fills your archive database with tagged saves. Tier 2 goes one step further and
**files each save somewhere you will look**: `route` labels every `Tagged` item with a destination,
and three attended stages turn a routed item into content there.

| Destination | CLI stage | Files a save as | Database env var |
|---|---|---|---|
| **Knowledge Extract** | `distribute` | an entry on a topic page | `NOTION_TOPICS_DATABASE_ID` |
| **Recipes** | `recipe` | one row per recipe | `NOTION_RECIPE_DATABASE_ID` (+ `NOTION_GROCERY_DATABASE_ID`, optional) |
| **Biz Research Log** | `intel` | a row per brand or lesson | `NOTION_RESEARCH_DATABASE_ID` |

You can adopt any one of them, or all three; none needs another. The stages are attended only — they
never run as part of `isa run --mode first-time|incremental`. A plain run stages its proposal and writes
no content, and `--apply` (and `--setup`) ask for confirmation first; `--yes` skips the prompt, and a
non-interactive run without it refuses. A plain `distribute` or `recipe` run does still mark items
already filed as `Distributed`; `intel` marks them only in `--apply`.
The database names above are the defaults the examples use. A database's title is yours to choose in
Notion; what must match is the route target — the page title for Knowledge Extract, and `target` in
`recipes.json` / `intel.json` for the other two.

### Routing

Copy `config/routes.example.json` to `config/routes.json` and give it one rule into each destination
you use. A rule maps a tag (or primary topic, collection or group) to a **route target** — the name of
a Knowledge Extract page, of the recipe database, or of the research database:

```json
{
  "by_tag": [
    ["pottery", "Ceramics"],
    ["recipe", "Recipes"],
    ["competitor", "Biz Research Log"]
  ]
}
```

Then `isa run --stage route`. How rules are matched, `--reroute` and the boundary check are under
[`routes.json`](#routesjson--optional-routing-committed-example). The `route_target` property and the
`Routed` / `Distributed` / `Misrouted` statuses are added to the archive when the route stage or a
destination stage first runs.

### Setting up a destination

The steps are the same for all three:

1. In Notion, create the destination database (for Knowledge Extract, the topic pages database).
   The generic name above is only a suggestion.
2. Open its **Connections** menu and add the same integration you gave the archive database.
3. Copy its 32-character id from the URL into `.env` under the variable in the table.
4. Run `isa run --stage <stage> --setup`. It adds what is missing — the destination's columns where it
   has any, and the two-way relation to the archive database — and reports what is live.
   - It shows its plan and asks before writing; `--yes` skips the prompt, and a non-interactive run
     refuses without it.
   - A relation you already made by hand is found by the database it points at and left alone.
   - Repeating it changes nothing once everything exists.
5. Add the destination's config file if it has one (below), then run the stage.

*Contract, not yet implemented:* today only `intel` has `--setup` (what it does is under Biz Research
Log). `distribute` gains it in Task 16 and `recipe` in Task 17, behaving as step 4 describes.

**Option values.** A select or multi-select value that is not among the column's live options is not
added by ISA in `intel`: it is dropped from the row and reported in the staging queue. Add the options
you want to those columns in Notion before the first run. The `recipe` stage does not check live
options; it writes the values it has, and what Notion does with an unknown option is not something ISA
handles.

### Knowledge Extract (`isa run --stage distribute`)

Files each routed save into a topic page as one **entry** — a bold lead, a link back to the post, and
labelled points under it — or a one-line pointer when the save is too thin for an entry. It adds after
your own writing and removes only what it wrote itself. Full behaviour: [Distribute](#distribute-optional).

**Notion setup.** Create a database whose rows are your topic pages (one page per route target, titled
exactly as the target is named in `routes.json`), share it, set `NOTION_TOPICS_DATABASE_ID`, then run
`isa run --stage distribute --setup`.

*Contract, not yet implemented (Task 16):* setup creates the relation from the archive to the pages
(default name `Knowledge Extract`) when the archive has none pointing at that database. It also creates
the `stage+action` multi-select on the topic pages database, with an `inbox` option, when it is
missing — an apply that places an item adds `inbox` to it.

**Pages.** A page may follow the optional template: the first `heading_1`
is the content anchor, and everything above it (table of contents, a `Quick Access` block) is left
untouched. `Quick Access`, if you have one, sits above that first heading_1 as a smaller heading
(H2 or H3). Distribute refuses a page whose first heading_1 is Quick Access, and `--rebuild` refuses a
page with a Quick Access heading below the first heading_1.

*Contract, not yet implemented (Task 16):* a page can also be **blank** — no template, no table of
contents, no Quick Access — and entries are then appended to the end of the page.

**Your text is guarded.** Distribute refuses to run without `data/kb-user-blocks.json` (or the file
named by `KB_USER_BLOCKS`). With no text of yours merged into entries, create it holding exactly:

```bash
mkdir -p data && echo '{}' > data/kb-user-blocks.json
```

**Config.** `config/run.json` → `distribute` (`backend`, `model`, `refuse_pages`, `widen_tables`; see
[`run.json`](#runjson--how-a-run-behaves-committed-example-runexamplejson)). `refuse_pages` lists pages
that hold only your own material, so nothing is filed into them.

**Commands.**

```bash
isa run --stage distribute --target "<page name>"             # stage a proposal + diff, no page write
isa run --stage distribute --target "<page name>" --apply     # confirm, then write
isa run --stage distribute --target "<page name>" --rebuild   # remove ISA's entries, keep your text
isa run --stage distribute --target "<page name>" --tables    # run only the table pass
```

**Advanced — the boundary check.** Give pages `Boundary`, `Boundary owns` and `Boundary redirects`
text properties describing what each page is for, and `isa run --stage route --boundary-check` asks a
model whether the page the tags picked really owns each item. It is a dry run first, then a replay of
the saved moves. Details under [`routes.json`](#routesjson--optional-routing-committed-example).
Without those properties, routing is by `routes.json` alone.

### Recipes (`isa run --stage recipe`)

Creates one new row per recipe in a recipe database: a title, a body with ingredients, numbered steps
and any tips, the post link in `Video Link`, and the axis columns below. Full behaviour:
[Recipe](#recipe-optional).

Today the stage fills `Cuisine`, `Taste`, `Course` and `Nutrition` (multi-select) and `Effort` (select)
from built-in value lists. The generic row — title, `Cuisine`, `Video Link` and nothing else unless
you configure it — is the contract (Task 17, below).

**Notion setup.** Create a database named `Recipes`, share it, set `NOTION_RECIPE_DATABASE_ID`, then
run `isa run --stage recipe --setup`. To have ingredient lines linked to a grocery list, also create a
`Groceries` database, share it and set `NOTION_GROCERY_DATABASE_ID`.

*Contract, not yet implemented (Task 17):* setup adds the missing axis and link columns and the
`Recipes` relation to the archive. With `NOTION_GROCERY_DATABASE_ID` set, setup also creates the
`Ingredients` relation from the recipe database to the grocery database when it is missing; matched
ingredient lines are written to it.

**Config.** `config/recipes.json`, from `config/recipes.example.json`: `target` (the route target you
gave the recipe database), `families` (an optional object mapping each dish family to a one-line
definition, used to title rows `Family - Variant`) and `tag_axes` (a deterministic map from an archive
tag to extra columns). Today `Cuisine`, `Taste`, `Course`, `Nutrition` and `Effort` are always asked of
the model and written from the built-in lists.

*Contract, not yet implemented (Task 17):* these keys are added.
- `axes` names the multi-select columns the model fills, each with its allowed values, or `null` to
  read the values live from the database's options (default `{"Cuisine": null}`).
- `effort` lists the allowed `Effort` values (a select column); when absent, `Effort` is not written
  or asked.
- `link_column` names the url column that holds the post link (default `Video Link`).
- Anything you leave out of the config is then not written and not asked of the model.

**Commands.**

```bash
isa run --stage recipe            # stage rows under tmp/recipe/, writes nothing
isa run --stage recipe --apply    # confirm, then create the rows
```

### Biz Research Log (`isa run --stage intel`)

For saves about a business you follow or learn from: one row per **brand** the save is about and one
per **lesson** it teaches, filled only with what the save itself states. Later saves of the same brand
pile onto its row, and only empty cells are written. Full behaviour:
[Intelligence Database](#intelligence-database-optional).

**Notion setup.** Create a database named `Biz Research Log`, share it, set `NOTION_RESEARCH_DATABASE_ID`,
then run `isa run --stage intel --setup`. It shows its plan and asks before it writes (`--yes` skips the
question; a non-interactive run refuses without it). It renames the title column to `Name`, adds every
configured column that is missing — by default `Kind` (Brand / Lesson), `Sells`, `Price`,
`Saved because`, `Instagram URL`, `Website` and `Research Status` (Imported / Enriched / Reviewed) —
gives `Kind` and `Research Status` the options the code writes, and creates the relation to the archive,
named `Biz Research Log`, when there is none. It never converts a column of the same name but another
type: it stops and says which. `--setup` cannot be combined with `--apply`, `--target`, `--rebuild` or
`--tables`. Add the options you want under `Saved because` yourself; a value with no live option is
dropped and listed in the staging queue.

**Config.** `config/intel.json`, from `config/intel.example.json`. The one key you must fill is
`business`: a line saying what your business makes or sells, which the model uses to judge what is
relevant. The shipped prompt is built around it and refuses to run without it. Everything else
defaults to the generic set: `target`, `columns`, constant cells, derived-cell and teach rules.

To change the prompt, copy `prompts/intel_v1.3.txt` into `config/prompts/` and edit it (see
[Configuration](#configuration)).

**Commands.**

```bash
isa run --stage intel                       # stage under tmp/intel/, writes nothing to the log
isa run --stage intel --apply               # confirm, then write
isa run --stage intel --source-id a,b,c     # limit to given source ids
isa run --stage intel --apply --accept-possible a,b
```

## Recipe (optional)

`distribute`'s sibling, for food saves. Where `distribute` **merges** an item into an existing
Knowledge-DB page, `recipe` creates **one new row per recipe** in a recipe database — so there is
nothing to merge, and the body is built as Notion blocks directly rather than through a markdown
round-trip (a two-column layout cannot survive one). Attended only, like `distribute`.

```bash
isa run --stage recipe
isa run --stage recipe --apply
```

Routing is ordinary: map the food tags in `config/routes.json` to the recipe DB's name, and the
`route` stage labels those items like any other. `config/recipes.json` (gitignored) carries the
destination name, the controlled list of dish **families** used to title rows `Family - Variant`,
and a deterministic map from archive tag to recipe property.

The first command writes nothing to the recipe DB. It resolves each routed item against the
existing rows — by the `Recipes` relation, or by the source's Instagram shortcode appearing in a
row's `Video Link` — and then:

- **already captured** (a row with content) → the item is marked `Distributed`, no model call;
- **a row with an EMPTY body** → the item stays `Routed` and is reported, never marked done
  against an empty page;
- **no row** → staged, structured by the backend, and written to `tmp/recipe/proposals.json`
  plus `rejections.json`.

An item whose source names no ingredients and no method is **not a recipe**: it is recorded with
the model's stated reason and `--apply` marks it `Misrouted`, rather than creating an empty row.

`--apply` creates each row with its body, then sets the two-way relation, then marks the item
`Distributed` — in that order, so the relation only ever exists where content actually landed. A
failed row write leaves the item `Routed` for the next run. Ingredient lines are matched to
existing grocery rows by name and **never create one**; anything unmatched is listed in
`tmp/recipe/unmatched_ingredients.json` for you to add by hand.

## Intelligence Database (optional)

`recipe`'s sibling, for the clothing-business saves routed to `Intelligence Database`. It files each save
into a row of the 🧠 Intelligence Database (IDB): one row per **brand the save is about** (not the poster),
one row per **lesson** for how-to content. It fills only what the save itself shows and leaves the shop
research to a later Cowork session. Attended only, like `distribute` and `recipe`.

Prerequisites: share the IDB with the `Insta Saves Archive` integration and set `NOTION_RESEARCH_DATABASE_ID`
in `.env`. Then run the one-off schema setup (it snapshots the IDB schema first, then renames the title
`Brand Name` → `Name`, adds each configured column the DB lacks, the options the code writes and a
two-way relation to the archive DB; it asks before writing):

```bash
isa run --stage intel --setup
```

```bash
isa run --stage intel                         # prepare + fill; writes nothing to the IDB
isa run --stage intel --apply                 # confirm, then write
isa run --stage intel --source-id a,b,c       # limit to given source ids
isa run --stage intel --apply --yes           # skip the confirm prompt
isa run --stage intel --apply --accept-possible a,b
```

`--setup` and `--apply` ask for confirmation; a non-interactive run refuses unless you pass `--yes`.

The first command stages everything under `tmp/intel/` and prints the counts of new brand rows, matched rows, *possible
matches* (listed), lesson rows and `kind = none` saves, plus missing options and cells ISA wanted to change but may not
(`preview.json` has the full list; `--apply` shows the same summary before it asks).
A brand is matched to an existing row by Instagram handle, then shop domain, then its **keys** — name,
handle and shop-domain stem with case, accents, spaces and punctuation removed. A key match to a row ISA
made merges into it, and two saves of one new brand in a run share one new row. A key match to one of
your own rows is only *proposed* (a *possible match*) — pass its source id to `--accept-possible` to merge;
otherwise it becomes a new row. A shop link on a host many brands share — link-in-bio pages (`linktr.ee`),
chat links (`wa.me`), marketplaces (`etsy.com`, `amazon.in`), short links — matches nothing and gives no key.

**What ISA writes:** `Name`, `Brand Type`, `Saved Coz`, `Instagram URL`, `Shop/Website`, `Country`, `City`,
`Technique`, `Product Categories`, `Research Status` (`Imported` only), `Kind` when configured (`Brand` or `Lesson`), `Discovery Source` (`IG Reels`, on
every row ISA creates — never on yours) and the `Insta Saves` relation, plus a `From saves` section in the
row body. A Competitor with no stated country gets `Country` = India (trust `inferred`), on a new row or one
whose `Brand Type` holds Competitor. Only **empty** cells are written; the one exception is adding `Learning`
to a filled `Brand Type`, and only on a row ISA made. A select value with no live option is dropped and
reported; this holds for the model's values, the constant cells, `Kind` and `Research Status`. `recipe` does not check live options at all. **ISA never writes** `Quick Notes`, `Ideas Sparked` or any other column.

`--apply` writes each row's body, cells and status and re-reads it; only when **every** row of a save verified
does it relate the save to all of them in one write and mark it `Distributed`. A save with a row that failed stays
`Routed` and unrelated — re-run `isa run --stage intel --apply` (the same staged replies): a row that already
holds the save's link is finished, not duplicated. `isa run --stage intel` clears the previous run's staged
replies before it stages new ones. A save the model calls neither brand nor lesson (`kind = none`) stays `Routed` with
`intel: none — <reason>` in its notes, and later runs skip it until that note is cleared. If more than 5% of
the saves come back `kind = none`, the dry run warns: stop and decide before applying.

After each apply ISA rebuilds `data/idb/cowork-handoff.md` from the run records in `data/idb/runs/`, every apply's queue in `data/idb/queue/` and a
live read of the IDB: a queue for the shop pass (brand rows with no `Shop/Website` yet — lesson rows are left
off), then each value ISA wrote with its source and trust level (`stated`, `inferred`, `default`). A cell you
edited since is marked `changed since ISA`; a disagreement the live cell already settles (equal, contained,
or the same URL) is dropped.

## Distribute (optional)

`route` only **labels** an item's destination (`route_target`); `distribute` is the stage that
files a routed item into its target page in the Knowledge DB and sets a two-way relation back to
the archive item. It's **attended only** — it never runs as part of `isa run --mode
first-time|incremental`, and every apply goes through a review. A page holds your own writing as
well as ISA's, so distribute only ever **adds after** your blocks and removes only what it wrote
itself.

```bash
isa run --stage distribute --target "<page name>"
isa run --stage distribute --target "<page name>" --apply
isa run --stage distribute --target "<page name>" --tables
```

**What it writes.** The model returns placement operations, not a rewritten page, and Python
applies them to the page's block tree. Each item becomes one **entry**: a bold lead, the item's
own link (`🔗 <title>`, or `🎬 Watch: <title>` for a reel), and labelled points nested under it
(`Why`, `How`, `Steps`, `Watch out`…; steps are numbered). One link per entry, never a line that
gathers several. An item that repeats an existing entry **merges** into it (its link is added); one
that covers your own text merges after your words, which stay untouched. An item too thin for an
entry (a cover slide, a promo) becomes a one-line **pointer** — it is filed, never rejected, so
distribute never sets `Misrouted`. New facts come only from the item's title and summary; a number
or name the item doesn't carry is refused and the call retried.

**Table pass.** `fill` then runs a second call that groups entries which share the same few facts
(websites, tools, fonts, prompts) into a table, with the IG link as the last column. `--tables`
runs only that pass, for a page with nothing new to file. A table of your own is never touched —
except the ones listed in `run.json` → `distribute.widen_tables` (block ids), which may gain
columns, and only if every cell you wrote comes through byte for byte.

**Your text is guarded.** `data/kb-user-blocks.json` (override with `KB_USER_BLOCKS`) lists blocks
known to be yours, matched by a hash of their live text — including your text that an ISA entry was
merged onto. Any block that isn't provably ISA's — it carries no item link belonging to this page — is
treated as yours anyway; a block that carries one is ISA's unless the file lists it. So the file is
**required**: `distribute` and `--rebuild` refuse when it is missing. A file holding `{}` is the
deliberate opt-out, for a workspace with no merged text; a page with no entry in it is classified
without one. A proposal that removes,
rewords, reorders or re-parents a block of yours, drops a link from it, or loses or invents a fact
is refused, with no override. `run.json` → `distribute.refuse_pages` lists pages that hold only
your own material; nothing is filed into them.

The first command writes **no page content**. It touches Notion in two small ways: it ensures the
archive schema has the distribute properties and statuses, and it marks items already linked to
the page as `Distributed` without a model call. It stages `tmp/distribute/<slug>/` — `review.txt`
(the page as it would read) and `diff.txt` (what changes) — and prints a summary: items placed,
tables, items skipped as already covered, items in no op (they stay `Routed`), and any guard
violation.

`--apply` prints the same summary and **refuses on a violation**. Interactively it asks **Review
or apply?** — *Review the diff first* prints the diff and then asks **Apply / Show the full diff /
Cancel**; *Apply now* writes at once; *Cancel* writes nothing and keeps the staged files. `--yes`
skips the prompt; a non-interactive run without it refuses.

Apply re-reads the live page and refuses if it changed since staging. Then it **appends** the
new blocks, re-reads the page and checks it equals the proposal, and only then trashes the blocks
the proposal replaces — so a failure before the check removes nothing, and an interrupted apply
re-run resumes instead of appending twice. Items are marked `Distributed` and linked to the page
only when their link is verified on it; an item named in no op stays `Routed`. An apply that placed at least
one item adds `inbox` to the page's `stage+action`.

### Rebuilding a page

If a page was written by an older prompt, `--rebuild` removes ISA's entries and returns the items
to `Routed`, keeping your text:

```bash
isa run --stage distribute --target "<page name>" --rebuild
```

It trashes every block that is provably ISA's (with its children), cuts a block ISA merged onto
back to your own words (using the recorded prefix length), and trashes a heading only when this
removal left it empty. Every other block stays. Items related to the page, or `Distributed` onto
it, go back to `Routed` with their `route_target` kept and the distribute notes cleared; an item
in any other status loses only its relation. An item whose link sits in a block of yours with no
recorded prefix stays related and `Distributed` — that block stays too. Items are reset **before**
the page is touched, then the page is re-read and the removal re-checked against your blocks; a
page that changed meanwhile is refused. Trashed blocks are restorable from Notion's trash.

`--rebuild` shows a preview and the confirmation (**Rebuild** / **Cancel**, `--yes` to skip,
refused non-interactively), is mutually exclusive with `--apply` and `--tables`, is idempotent,
and clears the page's staging directory. After it, run the stage and `--apply` to refile.

Requires `NOTION_TOPICS_DATABASE_ID` set in `.env` (see [Setup](#setup)).

## Failures, guardrails, backup

- **Failure triage:** `isa status` lists per-group `Failed` + remaining. `Failed` items keep partial data + `failure_notes`. Retry: `isa status --retry-failed`, then re-run the stage.
- **Enrich retries per item, not per batch:** the model returns tagging results as one JSON object per line; a line that doesn't parse is retried on its own, smaller batch, and only an item still unparsable after retries is marked `Failed` — a single bad reply never fails its whole batch.
- **No-content:** on the first full batch, investigate *why* an item has no transcript/OCR/caption (extraction bug? over-aggressive VAD? carousel scope?) before trusting the deterministic branch.
- **Guardrails:** set `guardrails.max_spend_usd` / `max_items_per_run` in `run.json`; the run stops before exceeding them.
- **Backup:** `isa backup` before any bulk re-run; `isa backup --restore-check` periodically (a backup never restored isn't a backup).

## Reprocessing

`extract_version` and `enrich_version` are independent:
- Re-extract (e.g. after a whisper upgrade) without re-enriching: `isa run --stage extract --reextract`.
- Re-tag a group's items enriched under an older enrich version (e.g. after a prompt upgrade) —
  an item tagged earlier can never elect a tag added since:

  ```bash
  isa run --stage enrich --group <name> --retag --dry-run   # count what would be requeued
  isa run --stage enrich --group <name> --retag             # requeue them
  isa run --stage enrich --group <name>                     # re-tag
  isa run --stage route --group <name>                      # re-route
  ```

  `--retag` selects the group's `Tagged` and `Routed` items whose `enrich_version` stamp does not
  carry the current version (`ENRICH_VERSION`), sends them back to `Extracted` and clears
  `route_target`. Items are selected by the group they are enriched under. `Distributed` items are
  never touched, because their page links carry the item title, which a re-enrich rewrites.
  Selection reads only the version stamp: an edit to `tags.json` alone, under the same
  `ENRICH_VERSION`, selects nothing.

`raw_extraction` is never overwritten, so re-parsing slides/audio never requires re-scraping Instagram.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Ollama not reachable` | `sudo systemctl start ollama` (or `ollama serve`); check `OLLAMA_BASE_URL` |
| `ANTHROPIC_API_KEY not set` (api backend) | add it to `.env`, or switch `enrich.backend` |
| `claude: command not found` (claude-p backend) | install the Claude CLI and ensure it's on PATH |
| Instagram redirects to login mid-run | session expired — delete `session_cookies.json`, re-run to re-auth |
| `HTTP 429` during extraction | raise inter-item delay; already-extracted items are skipped on re-run |
| Browser window doesn't appear (WSL) | run with `--headed` and ensure VcXsrv is running (`DISPLAY` set before the Playwright driver starts) |
| Transcript is gibberish on a music reel | ensure `transcript.vad: true` — VAD skips non-speech and prevents hallucination |
| Property errors on write | the pipeline auto-creates missing properties; verify the integration has edit access |

## Requirements

- Python ≥ 3.12; a Notion workspace + integration token; an Instagram account.
- Local extraction: `ffmpeg` (+ a GPU helps transcription; CPU works, slower).
- `local` enrich: [Ollama](https://ollama.com). `api` enrich: an Anthropic API key.
  `claude-p`/`claude-code`/`cowork`: a Claude Max subscription, no API key.

## Repo layout

```
cli/
  isa.py            parser, dispatch, tier-1 handlers
  destinations.py   route / distribute / recipe / intel handlers
insta_save/
  config/           env, run, collections, tags
  adapters/         Notion client, Instagram session and crawl
  backends/         enrich backends
  engines/          OCR, transcript
  helpers/          model calls, observability, TUI, backup
  orchestrator/     pipeline, sequencer, run control
  stages/           ingest, discover, select, extract, calibrate, enrich, deterministic
  routing/          route stage, boundary check, evaluation, routes config
  destinations/
    shared.py             helpers every destination uses
    knowledge_extract/    distribute stage
    recipes/              recipe stage
    biz_research_log/     intel stage
config/       your private config (gitignored): collections.json · tags.json · run.json
```

Private data (`config/collections.json`, `config/tags.json`, `.env`, `session_cookies.json`)
is gitignored and never committed.
