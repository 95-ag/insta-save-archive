# Insta-Save

Turn your Instagram saves into a searchable, organized Notion database — each post with a
**title, summary, and tags**, so you never need to re-open the original.

> **Status:** the one-call orchestrator (`isa run --mode first-time|incremental`) is live —
> a full clean run through every stage, resumable and crash-safe via Notion state, with a full unit suite.

## Contents

**Start here**
- [What it is](#what-it-is) — what Insta-Save does, in plain terms
- [Getting started](#getting-started) — ten steps, from a fresh clone to a working archive
- [Words used here](#words-used-here) — every term in one line

**Reference** (look things up when you need them)
- [Building the Notion workspace](#building-the-notion-workspace-isa-build-notion) · [Configuration](#configuration) · [Running](#running) · [Using what's saved](#using-whats-saved) · [Backends](#backends)
- [Calibration](#calibration) · [The enrich loop](#the-enrich-loop-session-backends)
- [Failures, guardrails, backup](#failures-guardrails-backup) · [Reprocessing](#reprocessing) · [Troubleshooting](#troubleshooting) · [Requirements](#requirements)
- Tier 2: [Overview](#tier-2--destinations-optional) · [Setup and config](#tier-2-setup-and-config) · [Routing](#routing) · [Using destination databases you already have](#using-destination-databases-you-already-have)
- [Knowledge Extract](#knowledge-extract-isa-run---stage-knowledge) · [Meal Planning](#meal-planning-isa-run---stage-meals) · [Biz Research Log](#biz-research-log-isa-run---stage-research) · [Tier 2 flags](#tier-2-flags)

**At the end**
- [How it works](#how-it-works) — the pipeline and the status flow
- [Repo layout](#repo-layout)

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

You give it one Notion page, and it builds the database inside. You tell it which saved collections
you care about, and run it. It works through them group by group and writes to Notion as it goes —
and if it's ever interrupted, it picks up right where it left off.

**Two ways to run it:** a **first-time** pass over your whole archive, and an **incremental** pass
you run later to pick up just the new saves.

There are two tiers:

- **Tier 1 — the archive.** One Notion row per saved post, with a title, a summary and tags.
  Everyone needs this.
- **Tier 2 — destinations (optional).** Files your saves onward: into topic pages (Knowledge Extract),
  into recipes (Meal Planning), or into a business research log (Biz Research Log).

Want the full picture of what happens to one post? See [How it works](#how-it-works), at the end.

## Getting started

Follow these ten steps in order. Each one starts with where it happens.
Steps 1 to 9 build the archive (Tier 1). Step 10 is the optional Tier 2.
Anything you want to look up later is under [Reference](#reference--look-things-up-when-you-need-them).

### Step 1 — What you need

*Before you start.*

- Python 3.12 or newer.
- `ffmpeg`, a program that handles audio and video. Step 2 installs it.
- A Notion account.
- An Instagram account.
- The `claude` command, installed and logged in. It is the default AI. To log in, run `claude` once and follow what it says.
- On Windows with WSL: an X server such as VcXsrv running, so the Instagram login window can open (step 7).

### Step 2 — Install the program

*In the terminal, in the project folder.*

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .
playwright install chromium
sudo apt install ffmpeg
```

The `sudo apt` line is for Debian, Ubuntu and WSL. On a Mac, use `brew install ffmpeg` instead.

You should now be able to run `isa --help` and see a list of commands.
Run `source .venv/bin/activate` again whenever you open a new terminal in this folder.

### Step 3 — Make a Notion integration

*In your browser, in Notion.*

An integration is the key that lets this program write to your Notion.
Notion's help calls integrations "connections".

- Make a new connection for your workspace. Notion keeps them under its **Settings**, in the **Connections** tab.
- If you don't see a Connections tab, turn on Developer Mode (see Notion's guide).
- Give it every content option Notion lists: "Read content only", "Write content only" and "Insert content".
  ISA reads your pages, writes to them and adds new ones.
- Copy the connection's secret (its API token) from the `•••` menu next to it.
- Keep the secret somewhere you can copy it from in step 5.

Notion changes its screens now and then. If yours look different, follow
[Notion's own guide](https://www.notion.com/help/create-integrations-with-the-notion-api).

### Step 4 — Make one empty page and connect it

*In Notion.*

ISA builds your workspace inside one page. An integration can only build inside a page you have
given it, so this is the one step ISA cannot do for you.

- Make a new, empty page. Name it anything.
- Connect your integration to that page. Open the page's `•••` menu, then **More**, then **Add connections**.
  Notion's guide: [add connections to pages](https://www.notion.com/help/add-and-manage-connections-with-the-api).
- Copy the page's link. Open the page's Share menu (or its `•••` menu) and choose **Copy link**.
- The page's 32-character id works too.
- Keep the link for step 6. It does not go into `.env`.

### Step 5 — Fill in `.env`

*In the terminal, then in an editor.*

```bash
cp .env.example .env
```

Open `.env` in an editor. Change two lines and leave every other line as it is:

```
NOTION_TOKEN=            # paste the secret from step 3
IG_USERNAME=your_handle        # your Instagram handle, without the @
```

The page link from step 4 goes to the next step, not into this file.
`.env` is private and is never committed.

### Step 6 — Build your Notion workspace

*In the terminal.*

```bash
isa build-notion
```

It builds your Notion workspace inside the page you connected. It only adds things. Nothing you
already have is changed. Here is what you will see:

- It asks for the page link from step 4. (Only if `.env` has no page yet.)
- It asks which parts you want. Tier 1, the archive, is always ticked. Tier 2 is optional.
  Space ticks a box, enter moves on.
- It shows a tree of what it will make, and what it will add to your folder. For example:

```text
In Notion — inside "<page title>":
  <page title>
  ├─ ISA Help                 (how-to page)
  ├─ Archive
  │   └─ Insta Saves          (database)
  └─ Knowledge Extract
      └─ Knowledge Extract    (database, 3 sample topics)

On your computer — in the project folder:
  .env      your page link and 2 database ids added
  config/   run.json, routes.json   (copied from the examples)
```

- It asks **Build it?** Answer yes to build, or cancel to change nothing.

When it finishes, open the page in Notion. You will see the sections it made, a short `ISA Help` page,
and an empty `Insta Saves` database. Then it prints what to do next.

To skip the questions, see [Building the Notion workspace](#building-the-notion-workspace-isa-build-notion).

### Step 7 — Find your Instagram collections

*In the terminal, then in a browser window.*

```bash
isa discover
```

- A browser window opens on Instagram. Log in yourself, including 2FA or a captcha.
  ISA never does that part. Your session is saved to `session_cookies.json`.
- On WSL, the window needs your X server running. If it does not appear, add `--headed`.
- Back in the terminal, it lists your saved collections. For each one it asks:
  - which **group** it belongs to;
  - in what order the groups run;
  - whether to **extract** it. `yes` means a transcript, slide text and an AI-written title and tags.
    `no` means the tags come straight from the collection name.

It writes your answers to `config/collections.json`. Run `isa discover` again any time; it only asks
about new or removed collections.

### Step 8 — First run

*In the terminal.*

```bash
isa run --mode first-time
```

It works through one group at a time: extract, then calibrate, then enrich.

- **Calibration** is the one pause. ISA proposes the tags it will use for the group. You review them,
  edit if you like, and lock them. Nothing is tagged until you lock.
- After that, ISA reads each post and writes its title, summary and tags.
- Spot-check the first group, then let it continue.

In Notion, the `Insta Saves` rows fill up. A row marked `Tagged` has its title, summary and tags.
If the run stops for any reason, run the same command again. It picks up where it stopped.
The full story is in [How it works](#how-it-works).

### Step 9 — Later runs

*In the terminal.*

```bash
isa run --mode incremental --fresh   # pick up new saves only
isa status                           # per-group counts, failures, what's left
isa backup                           # snapshot Notion to a JSON file
```

`--fresh` makes ISA look at Instagram again so new saves are found. The tag lists you locked in
step 8 are reused, so there is no calibration pause.

### Step 10 — Tier 2: file your saves onward (optional)

*Do this only after the archive works.*

Tier 2 files saves into topic pages (Knowledge Extract), recipes (Meal Planning) or a business
research log (Biz Research Log). Use any one of them, or all three.

- **In the terminal:** build the destinations you want, if step 6 did not.

```bash
isa build-notion --with knowledge,meals,research   # or: --with all
```

- **In an editor:** open `config/routes.json`. Add one rule for each of your own tags, saying which
  page or database it goes to. For research, also open `config/research.json` and write one line
  about your business in `business`.
- **In the terminal:** check where saves would go, then route them.

```bash
isa run --stage route --dry-run
isa run --stage route
```

- **In the terminal:** file them, one destination at a time. Each command first stages a proposal and
  writes nothing. Adding `--apply` asks you to confirm, then writes.

```bash
isa run --stage knowledge --target "<page name>"
isa run --stage knowledge --target "<page name>" --apply
isa run --stage meals
isa run --stage meals --apply
isa run --stage research
isa run --stage research --apply
```

In Notion, a filed save becomes an entry on a topic page, a row in `Recipes`, or a row in `Biz Research Log`.
Its archive row changes from `Routed` to `Distributed`.

The details are in the [Tier 2 reference](#tier-2--destinations-optional). For how routing and filing
fit into the pipeline, see [How it works](#how-it-works).

## Words used here

- **Archive** — the `Insta Saves` database in Notion. One row per saved post.
- **Tier** — a layer of the program. Tier 1 is the archive. Tier 2 is the optional destinations.
- **Destination** — a place in Notion where Tier 2 files a save: Knowledge Extract, Meal Planning or Biz Research Log.
- **`knowledge`, `meals`, `research`** — the three destination names you type.
  - `--stage knowledge` is Knowledge Extract.
  - `--stage meals` is Meal Planning.
  - `--stage research` is Biz Research Log.
  - The same word names its block in `run.json`.
- **Collection** — one of your saved folders on Instagram.
- **Group** — a set of collections you treat together. You choose the groups in `isa discover`.
- **Discover** — `isa discover`. It finds your collections and asks which group each belongs to.
- **Extract** — read what is inside a post: a transcript of the speech and the text on slides. A collection marked `extract=yes` gets this.
- **Enrich** — the AI writes a post's title, summary and tags.
- **Calibrate, calibration** — the one-time check per group where you review and lock the tags the AI may use.
- **Route** — pick the destination for a tagged post. It only labels the post. It does not file it.
- **Dry run** — `--dry-run`. Shows what would happen and writes nothing.
- **`--apply`** — writes a result that an earlier command only staged. It asks you to confirm first.
- **`--add-columns`** — adds the Notion columns a destination needs to a database you made yourself.
- **Names kept from older versions.** A few names are stored in Notion or on disk, so they keep their old spelling:
  - **`Distributed`** — the status of a save that has been filed into a destination.
  - **`Misrouted`** — the status of a save that could not be filed, for example a post that is not a recipe.
  - **`route_target`** — the archive column that holds the destination `route` picked.
  - **`distribute_notes`, `distribute_version`** — archive columns where filing records its notes and its prompt version.
  - **`stage+action`** — a column on the topic pages database. `inbox` marks a page that has new entries.
  - **`data/kb-user-blocks.json`** — the guard file that lists text of yours on a topic page, so ISA never removes it.
  - **`data/idb/`** — where the Biz Research Log keeps its run records and its handoff file.
  - **`v3.0-distribute`, `v1.0-recipe`, `v1.3-intel`** — the prompt version stamps written onto each filed save.
  - **`intel: none`** — the note left on a save that Biz Research Log found to be neither a brand nor a lesson.

---

## Reference — look things up when you need them

Everything below is for looking things up. You do not need to read it to get started.

## Building the Notion workspace (`isa build-notion`)

[Getting started](#getting-started) steps 3 to 6 walk through this once. This section is the full
reference for the command.

`isa build-notion` builds your Notion workspace inside one page you connected. It only adds. It never
uses a model, so it costs nothing and does the same thing every time.

```bash
isa build-notion                                                        # asks for the page and the parts
isa build-notion --page "<page link or id>"                             # skips the page question
isa build-notion --page "<page link or id>" --with knowledge,meals      # the archive plus two destinations
isa build-notion --with research                                        # add one later; --page is remembered
```

In a terminal with no flags it asks which parts to build. Tier 1 is always ticked. A part already
built (its database id is in `.env`) is shown ticked, and unticking it removes nothing.

- **`--page`** — the page you connected. A link or an id.
  - You only need it once. ISA stores it as `NOTION_PARENT_PAGE_ID`.
  - A different `--page` later is refused.
  - Without it, and with no page in `.env`, `isa build-notion` asks for the link.
- **`--with`** — which Tier 2 destinations to build: `knowledge`, `meals`, `research`, or `all`.
  - Separate several with commas.
  - With `--with`, it does not ask which parts.
  - Leave it out in a terminal and it asks.
- **`--yes`** — skip the **Build it?** question.
  - In a terminal, the page and tier questions are still asked.
  - Without it, `isa build-notion` shows its plan and asks first.
  - A run with no terminal and no `--yes` refuses.
  - With no terminal and no `--with`, only the archive is built.

Which command adds Notion columns, `isa build-notion` or `--add-columns`? See
[Which command adds Notion columns?](#which-command-adds-notion-columns).

### What `isa build-notion` builds

It shows you the plan as a tree, then makes it.

On your page it makes these sections, in this order:

- **Archive (Tier 1)** — the `Insta Saves` database. One row per saved post.
- **Knowledge Extract (Tier 2)** — a database of topic pages, with the `Boundary`, `Boundary owns` and `Boundary redirects` columns. When that database has no pages yet, it adds three sample topics: `Tips & How-tos`, `Ideas & Inspiration` and `Tools & Resources`.
- **Meal Planning (Tier 2)** — the `Recipes` and `Grocery` databases.
- **Biz Research Log (Tier 2)** — a database with a row per brand or lesson.

Each database is a full page of its own, and every column it makes has a short description in
Notion saying what it holds and whether you may edit it. At the top of the page there is a short intro
and a sub-page called `ISA Help`, which holds the how-to text for the tiers you chose.

It also tidies up your folder:

- **`.env`** — it writes each database id into `.env`, but only on a line that is missing or empty. A value
  already there is never changed. Every other line stays as it was.
- **`config/`** — it copies each template to its real name, but only when that file does not exist yet.
  Nothing is overwritten. The archive gets `run.json`. Knowledge Extract gets `routes.json`. Meal Planning
  gets `routes.json` and `meals.json`. Biz Research Log gets `routes.json` and `research.json`.
- **Guard file** — for Knowledge Extract it writes `{}` to `data/kb-user-blocks.json` (or the path in `KNOWLEDGE_USER_BLOCKS`) when that file
  is missing, and only when the topics database has no pages yet. A fresh database has none of your writing to protect.

`collections.json` and `tags.json` are not copied. `isa discover` and calibration write them.

Running it again is safe. It creates nothing that already exists, and it never replaces a database
whose id is in `.env`. If an id in `.env` cannot be read, it stops and names the variable: check
that the database is shared with the integration. If the page cannot be read, connect the
integration to it.

When it finishes, it shows the same tree with a tick against each thing made, then prints what is next:
`isa discover`, then `isa run --mode first-time`. After Biz Research Log, fill `business` in
`config/research.json`. After your first calibration, add a topic rule for each of your own tags to
`config/routes.json` (see [Routing](#routing)).

**`.env`** (secrets — never committed):

| Variable | Meaning |
|---|---|
| `NOTION_TOKEN` | Notion integration secret |
| `NOTION_PARENT_PAGE_ID` | the page you connected; written by `isa build-notion` |
| `NOTION_DATABASE_ID` | 32-char archive database ID; written by `isa build-notion` |
| `IG_USERNAME` | Instagram handle (no `@`) |
| `ANTHROPIC_API_KEY` | only for the `api` enrich backend |
| `OLLAMA_HOST` | only for `local`, and only if Ollama is not on the default `localhost:11434`; the Ollama client reads it. The startup check always tries `localhost:11434` |
| `DATA_DIR` | optional; durable app data — crawl snapshots, slide images, backups (default `data`). `TMP_DIR` is staging only and safe to wipe |
| `ENRICH_VERSION` | optional; overrides the default enrich prompt version (`v2.1-enrich`) |

The destination variables (Tier 2) are listed under [Tier 2 setup and config](#tier-2-setup-and-config).

### Using databases you already have

You do not have to use `isa build-notion`. If you already have the archive database, set it up by hand:
create a full-page database, create an integration (see [Getting started](#getting-started) step 3), connect it to the
database, then copy the integration secret and the 32-char database ID from the URL into `.env`. The
database must exist and be shared with the integration. Its title column stays as Notion made it, and
the tool creates the other columns it needs the first time you run it.

Then copy the templates you need from `config/` (see [Configuration](#configuration)). For a
destination you made by hand, see
[Using destination databases you already have](#using-destination-databases-you-already-have).

## Configuration

Config files tell the tool how to run and what your saves are called. They all live in `config/`.
`isa build-notion` copies the templates you need, so you edit a file rather than start one.
Everything there is gitignored except the `*.example.json` templates, so a new file stays private by default.

| File | Tier | What it holds | Template |
|---|---|---|---|
| `run.json` | 1 | how a run behaves | `run.example.json` |
| `collections.json` | 1 | groups, their order, and which collections get extracted | `collections.example.json` |
| `tags.json` | 1 | the tag vocabulary | `tags.example.json` |
| `routes.json` | 2 | tag / collection / group → route target | `routes.example.json` |
| `meals.json` | 2 | the Meal Planning destination | `meals.example.json` |
| `research.json` | 2 | the Biz Research Log destination | `research.example.json` |
| `prompts/` | 1 and 2 | your own copy of a shipped prompt | — |

The Tier 2 files are covered under [Tier 2 setup and config](#tier-2-setup-and-config).

**`config/prompts/`.** To change a model prompt, copy the shipped file from `prompts/` into
`config/prompts/` with the same filename, then edit the copy. A copy there replaces the shipped
prompt of that name. With no copy, the shipped prompt is used. (The loading code is
`insta_save/helpers/prompts.py`.)

<!-- help:config:archive -->
### `run.json` — how a run behaves

Template: `run.example.json`.

```json
{
  "mode": "first-time",
  "enrich": { "backend": "claude-p", "model": "claude-sonnet", "effort": "medium" },
  "extract": {
    "transcript": { "model": "base", "vad": true },
    "ocr": { "mode": "rapidocr" }
  },
  "batch": { "max_items": 15, "max_char_budget": 80000, "max_image_tokens": 120000 },
  "guardrails": { "max_items_per_run": null, "max_spend_usd": null }
}
```

- **`enrich.backend`** — which AI runs enrichment: `claude-p`, `api`, `local`, `cowork` or `claude-code` (see Backends in the README).
- **`enrich.model`, `enrich.effort`** — for `api`, effort sets the thinking budget. For `local`, it sets the model size. For session backends, it is advice only.
- **`extract.transcript.model`** — the speech model: `base`, `small` or `distil-large-v3`.
- **`extract.transcript.vad`** — a filter that skips non-speech. Leave it on.
- **`extract.ocr.mode`** — `none` or `rapidocr`. RapidOCR reads the text on every carousel and post slide. It keeps those images in `data/slides/<shortcode>/` for the vision enrich lane. It also reads sampled reel frames, which are not kept.
- **`batch.max_image_tokens`** — the most image tokens in one vision batch (about 1600 per slide). The text lane uses `max_char_budget` instead.
- **`guardrails`** — hard caps. A run stops before passing them. Set `max_spend_usd` if you use the `api` backend.

The `route`, `knowledge`, `meals` and `research` blocks belong to Tier 2 — see Tier 2 setup and config in the README.

### `collections.json` — groups, grouping and extract

Private, never committed.

```json
{
  "groups": ["GroupOne", "GroupTwo", "uncategorized"],
  "collections": {
    "Example Collection A": { "group": "GroupOne", "extract": true },
    "Example Collection B": { "group": "GroupTwo", "extract": false }
  }
}
```

- **`groups`** — an ordered list. Groups are processed in this order. You order about six groups, not every folder. Group names stay in this private file, never in committed code.
- **`group`** — the group a collection belongs to.
- **`extract`** — `true` means transcript, OCR and AI enrichment. `false` means the deterministic path: tags come from the collection, and the title comes from the caption or author.
- A post saved in several groups is enriched once, at its **last** `extract=yes` group in `groups` order.
- A post in no named collection goes to `uncategorized`, which is processed last.

Create or refresh this file with `isa discover`. The first run is interactive. Later runs only ask about new or removed collections and keep your notes.

### `tags.json` — tag vocabulary

Private, never committed. The list of tags the AI may use, each with a one-line definition. It is built during **calibration**, not by hand.

```json
{
  "content_type": { "tool": "a thing to use", "explainer": "how it works" },
  "groups":  { "GroupOne": { "seo": "search ranking & visibility" } },
  "cross_group": { "ai": "AI applied in a non-eng domain" }
}
```

Enrichment also picks one **primary topic** per post: what the post is mainly about. It must be one
of the post's own topics. If the AI's answer is not valid, the primary topic is left empty, not
guessed. It helps routing decide a post whose tags point at more than one page.
<!-- /help -->

## Running

These are the commands you use day to day. The full flag list follows them.

<!-- help:run:archive -->
### Run the archive

```bash
isa discover                  # surface collections + links; configure / diff
isa run --mode first-time     # bulk: per group → extract → calibrate → enrich
isa run --mode incremental    # delta: new saves only, reuse locked vocab
isa run --stage extract       # run a single stage
isa status                    # per-group counts: imported/extracted/tagged/failed/left
isa backup [--restore-check]  # snapshot Notion to JSON (+ optional restore test)
```

**First time:** for each group, `isa run` extracts, then calibrates (you review and lock the group's
tag vocabulary), then enriches. Spot-check, then move to the next group.

**Later:** the incremental run does the same steps on new saves only. It skips calibration because the
vocabulary is already locked.
<!-- /help -->

**Flag reference (allowed values):**
```
isa run   --mode  {first-time | incremental}        # default: incremental
          --stage {discover | ingest | select | extract | calibrate | enrich | deterministic | route | knowledge | meals | research}   # route…research are Tier 2
          --group <name>        # restrict to one group (e.g. calibrate a single group)
          --limit <N>           # cap items processed this run
          --lane  {text | vision}   # enrich only: limit to one lane (text=Reels/IGTV, vision=Carousels/Posts); omitted = drain text, then vision when the backend can see images
          --reextract           # re-run extract on already-Extracted items
          --retry-failed        # reprocess items currently in Failed
          --fresh               # force a current re-crawl (incremental mode)
          --apply               # enrich (session backends): apply the staged results.json
          --retag               # enrich only, needs --group: requeue items tagged under an older enrich version
          --dry-run             # compute the plan, no writes
          --headed              # show the browser window (needed for an Instagram login you do by hand)
          --collection <name>   # discover / ingest: crawl only this collection
          --confirm-removed <name>  # ingest: trust that this collection really lost posts, so drop their tag even when the crawl was incomplete; repeat per collection
          --select-mode {inline | editor}  # discover: how the new-collection prompt opens, inline (default) or in your editor
          --prepare             # enrich / deterministic (session backends): write the next batch for the agent to fill
isa status --retry-failed       # requeue Failed items to their inferred prior status
```
The Tier 2 flags are listed under [Tier 2 flags](#tier-2-flags). Leave out `--stage` to run the whole mode from start to end.

**Preflight** runs before every run. It checks that the backend is reachable, the Notion credentials are set and the engines can be imported. If a check fails, the run stops at once with a clear message.

## Using what's saved

<!-- help:use:archive -->
### Using the archive

Open `Insta Saves` in Notion. Each row is one saved post, with a title, a short summary, tags and a
link back to the original.

- **Find a post.** Use the search box on the database, or Notion's own search. The summary holds
  what the post says, so search for the idea, not the caption.
- **Narrow the list.** Filter on `tags` to see one topic, or on `status` to see how far a post got.
  `Tagged` means it is titled, summarised and ready to read.
- **Read it.** You rarely need to open the original. The summary is written from the speech and the
  slide text.
- **Make it yours.** Add your own columns or views. ISA only writes the columns it made.
<!-- /help -->

## Backends

Pick which AI does the enrichment. Set it once in `run.json`. The rest of the pipeline works the same with any of them:

| Backend | What it is | Automated | Vision | Cost |
|---|---|---|---|---|
| `claude-p` | headless `claude -p` subprocess (**default**) | yes | yes | Claude Max, no API key |
| `api` | Anthropic API | yes | yes | per-token |
| `local` | Ollama, on your machine | yes | – | free |
| `cowork` | a self-paced Claude Cowork loop | semi | yes | subscription |
| `claude-code` | a Claude Code session | semi | yes | subscription |

Extraction (transcript and OCR) always runs on your machine.

- Carousel and post slide images are saved and sent through a separate vision lane. Reels stay text-only.
- A `semi` backend is filled by an agent session. The session writes `results.json`, then `isa run --stage enrich --apply` applies it.

## Calibration

Calibration is where you agree on each group's tags before the full run, so little needs fixing later.

1. `isa run --stage calibrate --group "<Group>"` samples the group's `extract=yes` collections'
   items and the backend **proposes** a candidate vocab.
2. Review it in the interactive prompt. You can accept it, edit it topic by topic, or open the draft or the whole file in `$EDITOR`.
3. Preview the diff and **lock** it. Discarding asks you to confirm first.
4. The sequencer immediately re-plans that group into `enrich`.

A post saved in several groups gets the **union** of those groups' vocabularies. It is enriched once, when the **last** of its groups runs.

## The enrich loop (session backends)

This section only applies to the `claude-code` and `cowork` backends, where an agent session does the tagging. State lives in Notion and `tmp/enrich/`, so the loop survives a crash or a restart.

Enrich runs **two lanes per group**: text first, then vision.

**Text lane** (`--lane text`, default) — Reels/IGTV, text-only prompt:
1. `isa run --stage enrich --lane text` prepares the next batch → `tmp/enrich/prompt.txt`.
2. The session reads the prompt, writes `tmp/enrich/results.json`.
3. Results are applied to Notion (`Tagged`); repeat until drained.

**Vision lane** (`--lane vision`) — Carousels/Posts; prompt lists slide image paths to `Read`:
1. `isa run --stage enrich --lane vision` prepares the batch → prompt with `IMAGES:` blocks (absolute slide paths).
2. The session reads the prompt + each image, writes `results.json`.
3. Applied to Notion; repeat until drained.

In **Cowork**, one kickoff message per lane drives the loop. If the session dies, restart it and Notion's status picks up where it stopped.

The `claude-p`, `local` and `api` backends do steps 1 to 3 on their own. One call drains the text lane, then the vision lane if the backend can see images. `--lane` limits it to one lane. Session backends take one lane per call, and `text` when `--lane` is left out.

## Failures, guardrails, backup

What to do when something fails, and how to keep your data safe.

- **Failure triage:** `isa status` lists per-group `Failed` + remaining. `Failed` items keep partial data + `failure_notes`. Retry: `isa status --retry-failed`, then re-run the stage.
- **Retries are per item, not per batch.** The AI returns one JSON object per line. A line that does not parse is retried in a smaller batch. Only an item that still fails after the retries is marked `Failed`.
- **No content:** on the first full batch, find out *why* an item has no transcript, OCR text or caption before you trust the deterministic path. Possible causes are an extraction bug, a too-aggressive speech filter, or a carousel problem.
- **Guardrails:** set `guardrails.max_spend_usd` and `guardrails.max_items_per_run` in `run.json`. The run stops before passing them.
- **Backup:** run `isa backup` before any bulk re-run. Run `isa backup --restore-check` now and then, because a backup you have never restored is not proven.

## Reprocessing

Use this when you want to redo a step on posts that are already processed. `extract_version` and `enrich_version` are independent:
- Re-extract (e.g. after a whisper upgrade) without re-enriching: `isa run --stage extract --reextract`.
- Re-tag a group's items enriched under an older enrich version (e.g. after a prompt upgrade) —
  an item tagged earlier can never elect a tag added since:

  ```bash
  isa run --stage enrich --group <name> --retag --dry-run   # count what would be requeued
  isa run --stage enrich --group <name> --retag             # requeue them
  isa run --stage enrich --group <name>                     # re-tag
  isa run --stage route --group <name>                      # re-route (Tier 2)
  ```

  `--retag` selects the group's `Tagged` and `Routed` items whose `enrich_version` stamp does not
  carry the current version (`ENRICH_VERSION`), sends them back to `Extracted` and clears
  `route_target`. Items are selected by the group they are enriched under. `Distributed` items are
  never touched, because their page links carry the item title, which a re-enrich rewrites.
  Selection reads only the version stamp: an edit to `tags.json` alone, under the same
  `ENRICH_VERSION`, selects nothing.

`raw_extraction` is never overwritten, so re-parsing slides/audio never requires re-scraping Instagram.

## Troubleshooting

Common errors and what to do about them.

<!-- help:errors:archive -->
### Archive errors

| Symptom | Fix |
|---|---|
| `isa build-notion` stops and names an id in `.env` | that database cannot be read. First check it is shared with the integration (••• → Connections). Emptying the line makes `isa build-notion` create a new, empty database instead |
| `isa build-notion` says the page cannot be read | connect the integration to the page you gave `--page` |
| `isa build-notion` refuses a different `--page` | a page is already stored as `NOTION_PARENT_PAGE_ID`. Use that one, or change the line yourself |
| `Ollama not reachable` | `sudo systemctl start ollama` (or `ollama serve`); the startup check looks at `localhost:11434` (the Ollama client itself reads `OLLAMA_HOST`) |
| `ANTHROPIC_API_KEY not set` (api backend) | add it to `.env`, or switch `enrich.backend` |
| `claude: command not found` (claude-p backend) | install the Claude CLI and ensure it's on PATH |
| Instagram redirects to login mid-run | session expired — delete `session_cookies.json`, re-run to re-auth |
| `HTTP 429` during extraction | raise inter-item delay; already-extracted items are skipped on re-run |
| Browser window doesn't appear (WSL) | run with `--headed` and ensure VcXsrv is running (`DISPLAY` set before the Playwright driver starts) |
| Transcript is gibberish on a music reel | ensure `transcript.vad: true` — VAD skips non-speech and prevents hallucination |
| Property errors on write | the pipeline auto-creates missing properties; verify the integration has edit access |
<!-- /help -->

## Requirements

- Python ≥ 3.12; a Notion workspace + integration token; an Instagram account.
- Local extraction: `ffmpeg` (+ a GPU helps transcription; CPU works, slower).
- `local` enrich: [Ollama](https://ollama.com). `api` enrich: an Anthropic API key.
  `claude-p`/`claude-code`/`cowork`: a Claude Max subscription, no API key. For `claude-p`, run
  `claude` once and log in first. The Tier 2 stages use `claude -p` too.

## Tier 2 — destinations (optional)

Everything above fills your archive database with tagged saves. Tier 2 goes one step further. Insta-Save Archive
(ISA from here on) **files each save somewhere you will look**: `route` labels every `Tagged` item with a destination,
and three attended stages turn a routed item into content there.

| Destination | `--stage` | Files a save as | Database env var |
|---|---|---|---|
| **Knowledge Extract** | `knowledge` | an entry on a topic page | `NOTION_KNOWLEDGE_DATABASE_ID` |
| **Meal Planning** | `meals` | one row per recipe | `NOTION_RECIPE_DATABASE_ID` (+ `NOTION_GROCERY_DATABASE_ID`) |
| **Biz Research Log** | `research` | a row per brand or lesson | `NOTION_RESEARCH_DATABASE_ID` |

You can use any one of them, or all three. None needs another. The quickest way to start is
`isa build-notion --page "<link>" --with knowledge,meals,research` (see
[Building the Notion workspace](#building-the-notion-workspace-isa-build-notion)). It builds the
databases, so you do not have to.

- **`route`** also runs by itself inside `isa run --mode first-time|incremental`, once `routes.json`
  holds at least one `by_tag`, `by_collection` or `by_group` rule. A `by_primary_topic` rule alone
  does not switch it on.
- **The three destination stages** are attended only. They never run as part of a mode.
- **A plain run** stages a proposal and writes no content. It does mark saves that are already filed
  as `Distributed`, with no AI call.
- **`--apply` and `--add-columns`** ask you to confirm first. `--yes` skips the question. A
  non-interactive run without `--yes` refuses.

The database names above are the ones the examples use. You can title your databases anything in
Notion. What must match is the route target: the page title for Knowledge Extract, and `target` in
`meals.json` or `research.json` for the other two.

### Which command adds Notion columns?

Two commands add what a destination needs in Notion. Pick by how you started:

- **`isa build-notion`** — for a fresh start. It builds the databases itself, inside one page you
  connected, and adds their columns.
- **`isa run --stage <knowledge|meals|research> --add-columns`** — for databases you made yourself. It only
  adds the missing columns and relations to the databases named in `.env`. See
  [Using destination databases you already have](#using-destination-databases-you-already-have).

### Tier 2 setup and config

This section lists the settings every destination shares. If you ran `isa build-notion --with ...`, the
database ids and the config files are already in place.

**`.env`** — one database id per destination you use, plus optional version stamps. `isa build-notion` writes
the ids:

| Variable | Meaning |
|---|---|
| `NOTION_KNOWLEDGE_DATABASE_ID` | Knowledge Extract: the topic pages database id |
| `KNOWLEDGE_VERSION` | optional; overrides the default Knowledge Extract prompt version (`v3.0-distribute`) |
| `KNOWLEDGE_USER_BLOCKS` | optional; the user-block guard file `knowledge` requires (default `data/kb-user-blocks.json`) — see [Knowledge Extract](#knowledge-extract-isa-run---stage-knowledge) |
| `NOTION_RECIPE_DATABASE_ID` | Meal Planning: the recipe database id |
| `NOTION_GROCERY_DATABASE_ID` | Meal Planning: the grocery database id, to link ingredients |
| `MEALS_VERSION` | optional; overrides the default Meal Planning prompt version (`v1.0-recipe`) |
| `NOTION_RESEARCH_DATABASE_ID` | Biz Research Log: the research database id |
| `RESEARCH_VERSION` | optional; overrides the default Biz Research Log prompt version (`v1.3-intel`) |

**Config files** — `isa build-notion` copies the template from `config/`. Copy it yourself if you did not use `isa build-notion`:

| File | Template | Covered under |
|---|---|---|
| `routes.json` | `routes.example.json` | [Routing](#routing) |
| `meals.json` | `meals.example.json` | [Meal Planning](#meal-planning-isa-run---stage-meals) |
| `research.json` | `research.example.json` | [Biz Research Log](#biz-research-log-isa-run---stage-research) |

Knowledge Extract has no config file of its own beyond `routes.json`; its other settings are in `run.json`.

**`run.json` keys** (all optional; add them beside the Tier 1 keys):

```json
{
  "route": { "batch_size": 25 },
  "knowledge": { "refuse_pages": ["Personal Notes"], "widen_tables": [] },
  "meals": { "model": "claude-sonnet" },
  "research": { "model": "claude-sonnet" }
}
```

- **`route`** — `batch_size` (items per boundary-check call, default 25), `model` (defaults to the `knowledge` model). The check itself is the `--boundary-check` flag (see [Boundary check](#boundary-check-optional-a-flag)); an old `boundary_check` key here is ignored with a warning.
- **`knowledge`** — `model` (default `claude-sonnet`), `refuse_pages` (pages holding only your own material; nothing is filed into them), `widen_tables` (block ids of your tables a table pass may add columns to).
- **`meals`**, **`research`** — `model` for those stages; an absent key uses the `knowledge` model.

The three destination stages always run on `claude -p`, whatever `backend` says. A `backend` key in
these blocks is checked for a valid name, and only `knowledge.backend` has any effect: it sets the
size of each batch. Leave it out.

To change a stage's prompt, put your own copy in `config/prompts/` (see [Configuration](#configuration)):
`distribute_v3.0.txt`, `distribute_tables_v1.0.txt`, `recipe_v1.0.txt`, `intel_v1.3.txt` and
`route_boundary_v1.0.txt` are the Tier 2 prompts.

### Routing

Routing decides which destination each `Tagged` post should go to. You need it before any destination stage can find work.

`isa build-notion` copies `config/routes.example.json` to `config/routes.json`. If you did not use `isa build-notion`, copy
it yourself. Either way, it holds a rule into each destination. A rule maps a tag (or primary topic, collection or group) to a **route target** — the name of
a Knowledge Extract page, of the recipe database, or of the research database:

```json
{
  "by_primary_topic": { "topic-a": "Tools & Resources" },
  "by_tag": [
    ["tutorial", "Tips & How-tos"],
    ["inspo", "Ideas & Inspiration"],
    ["tool", "Tools & Resources"],
    ["recipe", "Recipes"],
    ["competitor", "Biz Research Log"]
  ],
  "by_collection": { "Example Collection A": "Ideas & Inspiration" },
  "by_group": { "GroupTwo": "Tips & How-tos" }
}
```

The first three `by_tag` rules send the content types to the three sample topics that `isa build-notion`
makes in an empty topics database. That way a save reaches a topic with no edits. The last two send recipes and brand research to
their own databases. A `by_primary_topic`, `by_collection` and `by_group` rule is an example: rename
the names to your own, or delete them.

After your first calibration, add a rule for each of your own tags and point it at one of your topic
pages. Use `isa run --stage route --dry-run` to see where saves would go.

Once `routes.json` has a rule, the run routes automatically. A target must be the exact title of a
page or database that exists, or the save goes nowhere. A tag rule only matches if that tag is in your
`tags.json` vocabulary.

Routing gives each post a `route_target`. The first rule that matches wins:

1. **The item's primary topic** — looked up in `by_primary_topic`, then as a tag in `by_tag`.
2. **`by_tag`** — an ordered list; the highest-listed tag the item carries wins, whatever order
   the item's own tags are in.
3. **`by_collection`**, then **`by_group`** — the defaults.

The primary topic goes first because it says what *this* post is about. A fixed tag order sends the
same tag combination to the same page every time.

Put a topic in `by_primary_topic`, not `by_tag`, when it should only route posts that are *about* it.
A `by_tag` rule would also catch every post that merely carries the tag. Leave `routes.json` out or
empty to keep posts at `Tagged`.

Run it with `isa run --stage route`. The `route_target` property and the `Routed` / `Distributed` /
`Misrouted` statuses are added to the archive when the route stage or a destination stage first runs.

Routing only evaluates items still at `Tagged` — editing `routes.json` doesn't retroactively move
items already `Routed`. To re-evaluate those against the current file:

```bash
isa run --stage route --reroute             # re-evaluate Routed items, write changes
isa run --stage route --reroute --dry-run   # preview before/after counts, write nothing
```

#### Boundary check (optional, a flag)

`isa run --stage route [--reroute] --boundary-check` asks a model, in batches of `batch_size`
(default 25), whether the page the tags propose actually owns each item by its live `Boundary` text.

- It moves the item to the page that does own it.
- It leaves the item `Tagged` when none does.
- It needs `Boundary`, `Boundary owns` and `Boundary redirects` text properties on the topic pages,
  describing what each page is for. Without them, routing is by `routes.json` alone.
- A proposal that is not a candidate page stands untouched. That means a page with no `Boundary` text,
  a page in `knowledge.refuse_pages`, or another stage's target such as the recipe or research database.

Run it with `--dry-run` first.

- The dry run calls the model and prints each item it would move, with the model's reason.
- It writes nothing to Notion.
- It saves its decisions to `data/route-eval/boundary-decisions.json`.

The live run is the same command without `--dry-run`.

- It never calls the model. It writes exactly those saved moves.
- It refuses when there is no saved dry run.
- It refuses when its `--reroute` / `--group` / `--source-id` / `--limit` differ from the dry run's.
- It refuses when it selects an item the dry run never decided.
- A live run with no failure deletes the file, so each dry run is applied once.

Only the CLI runs the check. A sequencer `isa run` never does.
`isa run --stage route --build-key` freezes the hand-placement answer key.
`--evaluate` scores the check against it. Neither writes to Notion.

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

### Using destination databases you already have

`isa build-notion --with ...` builds these databases for you. This section is for a destination database you
made yourself. The steps are the same for all three destinations:

1. In Notion, create the destination database (for Knowledge Extract, the topic pages database).
   The generic name above is only a suggestion.
2. Open its **Connections** menu and add the same integration you gave the archive database.
3. Copy its 32-character id from the URL into `.env` under the variable in the table.
4. Run `isa run --stage <stage> --add-columns`. It adds what is missing — the destination's columns where it
   has any, and the two-way relation to the archive database — and reports what is live.
   - It shows its plan and asks before writing; `--yes` skips the prompt, and a non-interactive run
     refuses without it.
   - A relation you already made by hand is found by the database it points at and left alone.
   - It never converts or repoints a property of the same name: it stops and says which one to rename
     or remove.
   - Repeating it changes nothing once everything exists.
   - `--add-columns` cannot be combined with `--apply`, `--target`, `--rebuild` or `--tables`.
5. Add the destination's config file if it has one (below), then run the stage.

**Option values.** In `research`, a select or multi-select value that is not among the column's live
options is not added by ISA: it is dropped from the row and reported in the staging queue, so add the
options you want to those columns in Notion before the first run. In `meals`, the model is given the
allowed values — the list under `axes` in `meals.json`, or the column's live options when the entry
is `null` — and a reply outside them rejects that save, which `--apply` marks `Misrouted` with the
reason. Values from `tag_axes` are written as configured and are not checked against the live options.

### Knowledge Extract (`isa run --stage knowledge`)

`route` only **labels** an item's destination (`route_target`); `knowledge` files a routed item into
its target topic page and sets a two-way relation back to the archive item. It is attended only, and
every apply goes through a review. A page holds your own writing as well as ISA's, so `knowledge` only
ever **adds after** your blocks and removes only what it wrote itself.

**Notion setup.** `isa build-notion --with knowledge` makes all of this for you: the database, the relation, `stage+action`, and, when the topics database has no pages yet, the three sample topic pages and the guard file. If you made your own, create a database whose rows are your topic pages (one page per route target, titled
exactly as the target is named in `routes.json`), share it, set `NOTION_KNOWLEDGE_DATABASE_ID`, then run
`isa run --stage knowledge --add-columns`. `--add-columns` creates:
- the two-way relation from the archive to the pages (named `Knowledge Extract`), when no archive
  property already points at that database;
- the `stage+action` multi-select on the topic pages database, with an `inbox` option, when it is
  missing (an existing `stage+action` without `inbox` gets the option). An apply that placed at least
  one item adds `inbox` to the page's `stage+action`;
- `Boundary`, `Boundary owns` and `Boundary redirects` rich-text columns on the topic pages database,
  when missing, empty for you to fill (an existing column of any type is left alone).

It refuses when `stage+action` exists as another type, or when the archive already has a different
property named `Knowledge Extract`.

**Pages.** A page may be **blank**: no template, no table of contents, no Quick Access. Entries are then
appended to the end of the page. A page may also follow the optional template: the first `heading_1`
is the content anchor, and everything above it (table of contents, a `Quick Access` block) is left
untouched. `Quick Access`, if you have one, sits above that first heading_1 as a smaller heading
(H2 or H3). `knowledge` refuses a page whose first heading_1 is Quick Access, and `--rebuild` refuses a
page with a Quick Access heading below the first heading_1. `--rebuild` also refuses a page with no
`heading_1` at all, because without one ISA cannot tell its own entries from your writing; normal
`knowledge` runs still add entries to such a page.

**Your text is guarded.** `isa run --stage knowledge` and `--rebuild` refuse to run without the file
`data/kb-user-blocks.json` (or the file named by `KNOWLEDGE_USER_BLOCKS`).

- The file lists blocks known to be yours, matched by a hash of their live text. This includes your
  text that an ISA entry was merged onto.
- A block that is not provably ISA's is treated as yours anyway. It is ISA's only if it carries an item link belonging to this page, and the file does not list it.
- A file holding `{}` is the deliberate opt-out, for a workspace with no merged text. A page with no entry in the file is classified without one.

If none of your text has been merged into entries, create the file with exactly this:

```bash
mkdir -p data && echo '{}' > data/kb-user-blocks.json
```

A proposal that removes, rewords, reorders or re-parents a block of yours, drops a link from it, or
loses or invents a fact is refused, with no override. `run.json` → `knowledge.refuse_pages` lists
pages that hold only your own material; nothing is filed into them.

**What it writes.** The model returns placement operations, not a rewritten page. Python applies them
to the page's block tree. Each item becomes one **entry**:

- a bold lead;
- the item's own link (`🔗 <title>`, or `🎬 Watch: <title>` for a reel);
- labelled points nested under it (`Why`, `How`, `Steps`, `Watch out`…; steps are numbered).

There is one link per entry, never a line that gathers several.

- An item that repeats an existing entry **merges** into it, and its link is added.
- An item that covers your own text merges after your words, which stay untouched.
- An item too thin for an entry (a cover slide, a promo) becomes a one-line **pointer**. It is filed, never rejected, so `knowledge` never sets `Misrouted`.
- New facts come only from the item's title and summary. A number or name the item does not carry is refused and the call is retried.

**Table pass.** `fill` then runs a second call that groups entries which share the same few facts
(websites, tools, fonts, prompts) into a table, with the IG link as the last column. `--tables`
runs only that pass, for a page with nothing new to file. A table of your own is never touched —
except the ones listed in `run.json` → `knowledge.widen_tables` (block ids), which may gain
columns, and only if every cell you wrote comes through byte for byte.

**Commands.**

<!-- help:run:knowledge -->
#### Run Knowledge Extract

Route first (`isa run --stage route`), then file one topic page at a time. It stages a proposal first,
so nothing is written until you apply.

```bash
isa run --stage knowledge --target "<page name>"             # stage a proposal + diff, no page write
isa run --stage knowledge --target "<page name>" --apply     # confirm, then write
isa run --stage knowledge --target "<page name>" --rebuild   # remove ISA's entries, keep your text
isa run --stage knowledge --target "<page name>" --tables    # run only the table pass
```
<!-- /help -->

The first command writes **no page content**. It touches Notion in two small ways: it ensures the
archive schema has the `distribute_*` columns and the `Routed` / `Distributed` / `Misrouted` statuses, and it marks items already linked to
the page as `Distributed` without a model call. It stages `tmp/knowledge/<slug>/` — `review.txt`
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
only when their link is verified on it; an item named in no op stays `Routed`.

**Rebuilding a page.** If a page was written by an older prompt, `--rebuild` removes ISA's entries and
returns the items to `Routed`, keeping your text. It trashes every block that is provably ISA's (with
its children), cuts a block ISA merged onto back to your own words (using the recorded prefix length),
and trashes a heading only when this removal left it empty. Every other block stays. Every item related
to the page loses its relation. One that is `Distributed` or `Misrouted` also goes back to `Routed`,
with its `route_target` kept and its `distribute_notes` cleared; an item in any other status loses only its relation. An item whose link sits
in a block of yours with no recorded prefix stays related and `Distributed` — that block stays too.
Items are reset **before** the page is touched, then the page is re-read and the removal re-checked
against your blocks; a page that changed meanwhile is refused. Trashed blocks are restorable from
Notion's trash.

`--rebuild` shows a preview and the confirmation (**Rebuild** / **Cancel**, `--yes` to skip,
refused non-interactively), is mutually exclusive with `--apply` and `--tables`, is idempotent,
and clears the page's staging directory. After it, run the stage and `--apply` to refile.

<!-- help:config:knowledge -->
#### Knowledge Extract config

- **`config/routes.json`** — says which tag goes to which topic page. A target is a page title in your
  Knowledge Extract database. Add a rule for each of your own tags. See Routing in the README.
- **`config/run.json`, `knowledge`** — `model`, `refuse_pages` (pages of your own writing that nothing
  is filed into) and `widen_tables` (your tables a table pass may add columns to).
- **`data/kb-user-blocks.json`** — the guard file. `{}` is right for a fresh workspace.
- **`NOTION_KNOWLEDGE_DATABASE_ID`** — in `.env`. Written by `isa build-notion`.
<!-- /help -->

<!-- help:use:knowledge -->
#### Using your topic pages

Open `Knowledge Extract` and pick a topic page. Each save is an entry: a bold lead, a link back to the
post (`🔗`, or `🎬 Watch:` for a reel) and a few labelled points such as `Why`, `How` and `Steps`.

- **Jump from a post.** On a row in `Insta Saves`, the `Knowledge Extract` column links to the page that holds it.
- **Write your own.** Add anything you like to a page. ISA only adds after your blocks, and it never
  rewrites or removes them.
- **Pick the right page.** `isa build-notion` adds the `Boundary` columns (empty). Fill in what a page owns and
  what it redirects, and the boundary check can place saves by them.
<!-- /help -->

<!-- help:errors:knowledge -->
#### Knowledge Extract errors

| Symptom | Fix |
|---|---|
| `knowledge` refuses without the guard file | create it: `mkdir -p data && echo '{}' > data/kb-user-blocks.json` |
| A proposal is refused for a lost line, or a changed link | by design, with no override. Restore the line in `proposed.md`, or run `fill` again |
| `--apply` refuses: the page changed since staging | run the stage again without `--apply`, then apply |
| Items stay `Routed` | the proposal named them in no operation. Read `review.txt` under `tmp/knowledge/` |
| `--rebuild` refuses a page | the page has no heading level 1, or has a Quick Access heading below the first one |
| `--add-columns` stops on a property | a property of that name has another type. Rename or remove it |
<!-- /help -->

**Advanced — the boundary check.** `isa build-notion` adds `Boundary`, `Boundary owns` and `Boundary redirects`
text columns to the topic pages. Fill them in to describe what each page is for, and `isa run --stage route --boundary-check` asks a
model whether the page the tags picked really owns each item. See
[Boundary check](#boundary-check-optional-a-flag).

### Meal Planning (`isa run --stage meals`)

Use this for food saves. Meal Planning is the `Recipes` and `Grocery` databases. It creates **one new row per recipe** in a recipe database you own. Each row has
a title, a body (ingredients, numbered steps, any tips), the post link, and the columns you choose, such
as cuisine.

It is the sibling of `knowledge`, but there is nothing to merge: every recipe is a new row. So the body
is built as Notion blocks directly, not through markdown (markdown cannot make a two-column layout).
Like `knowledge`, it is attended only.

**Set it up.** `isa build-notion --with meals` makes the `Recipes` and `Grocery` databases for you, with the
relations and the starting options from `meals.json`. To use databases you already have:

1. Create a database named `Recipes`. Its title column must be `Name`. Share it with your integration.
2. Create a database named `Grocery`. Its title column must be `Name`. Share it too. The stage matches
   each ingredient line against it, and `--apply` stops with an error without it.
3. Set `NOTION_RECIPE_DATABASE_ID` and `NOTION_GROCERY_DATABASE_ID`.
4. Copy `config/meals.example.json` to `config/meals.json` and edit it (see
   [Meal Planning config](#meal-planning-config)).
5. Run `isa run --stage meals --add-columns`.

`--add-columns` adds what is missing:
- each configured axis as a multi-select, with its values as options;
- `Effort` as a select, when `effort` is configured;
- the link column as a url;
- configured values that an existing column lacks;
- the `Recipes` relation from the archive to the recipe database, when none exists;
- the `Ingredients` relation from the recipe database to the grocery database, when it is missing.

A column set to `null` in `axes` reads its values from the database's options, and `--add-columns` creates a new
column with no options. For those columns, add the options in Notion before the first run. The model is
shown only each value's name, so pick names that explain themselves.

**Run it**

<!-- help:run:meals -->
#### Run Meal Planning

Route first (`isa run --stage route`), then stage the rows and apply them. Staging creates nothing.

```bash
isa run --stage meals             # stage rows under tmp/meals/, creates no rows
isa run --stage meals --apply     # confirm, then create the rows
```
<!-- /help -->

The first command writes nothing to the recipe database. It checks each routed item against the
existing rows, by the `Recipes` relation or by the post's Instagram shortcode in a row's link column.
Then, for each item:

- **A row with content already exists.** The item is marked `Distributed`. No model call.
- **A row exists but its body is empty.** The item stays `Routed` and is reported. It is never marked
  done against an empty page.
- **No row exists.** The item is staged. The backend structures it, and the result goes to
  `tmp/meals/proposals.json` plus `rejections.json`.

Two cases are rejected rather than written:
- A post with no ingredients and no method is **not a recipe**. The model's reason is recorded, and
  `--apply` marks the item `Misrouted` instead of creating an empty row.
- A reply with axis values outside the allowed set is rejected the same way.

`--apply` does three things, in this order:
1. creates each row with its body;
2. sets the two-way relation;
3. marks the item `Distributed`.

This order means the relation only exists where content landed. If a row write fails, the item stays
`Routed` for the next run.

- A post with two distinct dishes gets one row per dish. The item is marked `Distributed` only when every
  row was written.
- Ingredient lines are matched to existing grocery rows by name. A match **never creates** a grocery row.
- Anything unmatched is listed in `tmp/meals/unmatched_ingredients.json`, for you to add by hand.

<a id="meal-planning-config"></a>
<!-- help:config:meals -->
#### Meal Planning config

`config/meals.json`, from `config/meals.example.json`. Only `target` is required.

| Key | What it does |
| --- | --- |
| `target` | The route target you gave the recipe database. Your `routes.json` rules send recipe saves to this name. |
| `families` | Maps each dish family to a one-line definition. Rows are titled `Family - Variant`. A family is optional: a dish with no siblings takes a bare title. |
| `axes` | The multi-select columns the model fills, each with its allowed values. Use `null` to read the values live from the column's options (add those options in Notion first; `--add-columns` makes such a column with none). Default `{"Cuisine": null}`. Only these columns are asked of the model and written. |
| `effort` | The allowed values of an `Effort` select column. When absent, `Effort` is neither asked nor written. |
| `link_column` | The url column that holds the post link. Default `Video Link`. |
| `tag_axes` | Maps an archive tag to values for configured axes. They are combined with what the model states. |
| `ingredient_aliases` | Maps an ingredient word to the grocery row it should resolve to. |
| `ingredient_ignore` | Ingredient words that are not groceries. They are never reported as unmatched. |

With `null` in `axes`, the stage stops with a message when the column is missing from the database, is not
a select or multi-select, or has no options.
<!-- /help -->

<!-- help:use:meals -->
#### Using your recipes

Open `Recipes`. Each row is one recipe, with the ingredients, the steps and a link to the post.

- **Find a dish.** Filter by `Cuisine`, `Taste`, `Course` or `Effort`, or search the title.
- **Plan a shop.** Each ingredient links to a row in `Grocery`. Open a row there to see every recipe
  that uses it.
- **Fill the gaps.** Ingredients ISA could not match are listed in `tmp/meals/unmatched_ingredients.json`.
  Add them to `Grocery` by hand. ISA never adds grocery rows itself.
<!-- /help -->

<!-- help:errors:meals -->
#### Meal Planning errors

| Symptom | Fix |
|---|---|
| `--apply` stops with an error about groceries | set `NOTION_GROCERY_DATABASE_ID` and share the `Grocery` database with the integration. `isa build-notion --with meals` makes it |
| A save became `Misrouted` | the post was not a recipe, or a value fell outside the allowed list. The reason is in its notes |
| A save stays `Routed` | a row exists for it but the body is empty. Fill the row, or delete it and run again |
| A value is missing from a column | with `null` under `axes`, the options are read from Notion. Add the option there first |
| `--add-columns` stops on a property | a property of that name has another type. Rename or remove it |
<!-- /help -->

### Biz Research Log (`isa run --stage research`)

Use this for saves about a business you follow or learn from. It writes rows into a research database:
- one row per **brand** the save is about (not the poster);
- one row per **lesson** the save teaches (how-to content).

Rows hold only what the save itself states. Shop research is left to a later pass. Later saves of the
same brand pile onto its row, and only empty cells are written. Like `knowledge` and `meals`, it is
attended only.

**Set it up.** `isa build-notion --with research` makes the database, its columns and the relation for you.
After it, fill `business` in `config/research.json`. To use a database you already have:

1. Create a database named `Biz Research Log` and share it with your integration.
2. Set `NOTION_RESEARCH_DATABASE_ID`.
3. Copy `config/research.example.json` to `config/research.json` and edit it (see
   [Biz Research Log config](#biz-research-log-config)). You must fill `business`.
4. Run `isa run --stage research --add-columns`.

`--add-columns` first shows its plan and asks before writing. `--yes` skips the question. A non-interactive run
refuses without `--yes`. When nothing needs setting up, it says so and stops. Otherwise, once you
confirm, it saves a copy of the log's schema to `data/idb/idb-schema-<UTC time>.json` and then:
- renames the title column to `Name`;
- adds every configured column that is missing. By default these are `Kind` (Brand / Lesson), `Sells`,
  `Price`, `Saved because`, `Instagram URL`, `Website` and `Research Status` (Imported / Enriched /
  Reviewed);
- gives `Kind` and `Research Status` the options the code writes;
- creates the relation to the archive, named `Biz Research Log`, when there is none.

It never converts a column that has the same name but another type. It stops and says which one.

Add the options you want under `Saved because` yourself. A value with no live option is dropped and
listed in the staging queue.

**Run it**

<!-- help:run:research -->
#### Run Biz Research Log

Route first (`isa run --stage route`), then stage and apply. Staging writes nothing to the log.

```bash
isa run --stage research                         # prepare + fill; writes nothing to the log
isa run --stage research --apply                 # confirm, then write
isa run --stage research --source-id a,b,c       # limit to given source ids
isa run --stage research --apply --yes           # skip the confirm prompt
isa run --stage research --apply --accept-possible a,b
```
<!-- /help -->

The first command stages everything under `tmp/research/`. It prints these counts:
- new brand rows;
- matched rows;
- *possible matches* (listed);
- lesson rows;
- saves with `kind = none`;
- missing options, and cells ISA wanted to change but may not.

`preview.json` has the full list. `--apply` shows the same summary before it asks.

A save the model calls neither brand nor lesson (`kind = none`) stays `Routed`, with
`intel: none — <reason>` in its notes. Later runs skip it until you clear that note. If more than 5% of
the saves come back `kind = none`, the dry run warns. Stop and decide before applying.

**How a brand is matched.** ISA tries these in order:
1. the Instagram handle;
2. the shop domain;
3. its **keys**: the name, handle and shop-domain stem, with case, accents, spaces and punctuation removed.

What a key match does:
- A match to a row ISA made merges into it.
- Two saves of one new brand in the same run share one new row.
- A match to one of your own rows is only *proposed* (a *possible match*). Pass its source id to
  `--accept-possible` to merge. Otherwise it becomes a new row.
- A shop link on a host many brands share matches nothing and gives no key. Examples: link-in-bio pages
  (`linktr.ee`), chat links (`wa.me`), marketplaces (`etsy.com`, `amazon.com`) and short links.

**What `--apply` does.** It writes each row's body, cells and status, then re-reads the row.
- Only when **every** row of a save verified does it relate the save to all of them in one write and mark
  it `Distributed`.
- A save with a row that failed stays `Routed` and unrelated. Re-run `isa run --stage research --apply` with
  the same staged replies. A row that already holds the save's link is finished, not duplicated.
- `isa run --stage research` clears the previous run's staged replies before it stages new ones.

**What ISA writes.**
- `Name`.
- The kind column (`Brand` or `Lesson`), when configured.
- The cells the model states for the other configured columns. By default: `Sells`, `Price`,
  `Saved because`, `Instagram URL` and `Website`.
- `Research Status`, as `Imported` only.
- The `constant_cells` columns, on every row ISA creates. Never on yours.
- Derived cells, when configured.
- The relation to the archive, plus a `From saves` section in the row body.

The rules around those writes:
- Only **empty** cells are written. The one exception is adding the `teach_rule` value to a filled type
  column, and only on a row ISA made.
- A select value with no live option is dropped and reported. This holds for the model's values, the
  constant cells, the kind column and `Research Status`.
- **ISA never writes** any column that is not in `columns`.

**The Cowork handoff.** After each apply, ISA rebuilds `data/idb/cowork-handoff.md` for a later research
pass (it was written for a Claude Cowork session). It is built from the run records in `data/idb/runs/`,
every apply's queue in `data/idb/queue/`, and a live read of the log. It holds:
- a queue for the shop pass: brand rows with no website yet. With a `teach_rule` configured, lesson rows
  are left off;
- each value ISA wrote, with its source and trust level (`stated`, `inferred` or `default`).

A cell you edited since is marked `changed since ISA`. A disagreement the live cell already settles
(equal, contained, or the same URL) is dropped.

<a id="biz-research-log-config"></a>
<!-- help:config:research -->
#### Biz Research Log config

`config/research.json`, from `config/research.example.json`. The one key you must fill is
`business`: a line saying what your business makes or sells, which the model uses to judge what is
relevant. The shipped prompt is built around it and refuses to run without it. Every other key has a
generic default.

| Key | What it does |
| --- | --- |
| `business` | Required. One line on what your business makes or sells. |
| `target` | The route target, and the heading of the Cowork handoff file. Default `Biz Research Log`. |
| `columns` | The column name → type map (`title`, `select`, `multi_select`, `rich_text` or `url`). The model fills every column here except `Name`, `Research Status`, the kind column and the constant-cell columns. |
| `kind_column` | The column that holds `Brand` or `Lesson`. `null` writes none. |
| `type_column` | The column whose values classify a row. `derived_cells` and `teach_rule` read it, and it must then be a multi-select. Default `Kind`. |
| `url_column` | The column that holds the Instagram link. |
| `website_column` | The column that holds the shop or site link. |
| `constant_cells` | Cells written the same on every row ISA creates, never on yours. |
| `derived_cells` | Rules of the form `{when_column, when_value, then_column, then_value, trust}`. `then_column` takes `then_value` when the type column holds `when_value` and the save states nothing for `then_column`. |
| `teach_rule` | `{column, value, content_types, min_steps}`. A brand row also names `value` in `column` when its save teaches: by a `content_types` format, or by stating at least `min_steps` steps and not being a promo. Off by default. |
| `priority_values` | Type values the Cowork handoff lists first. |
<!-- /help -->

<!-- help:use:research -->
#### Using your research log

Open `Biz Research Log`. Each row is a brand a save was about, or a lesson a save taught.

- **Browse by kind.** Filter on `Kind` for brands or lessons, and on `Research Status` to see which
  rows are `Imported`, `Enriched` or `Reviewed`.
- **Read the source.** A row's body has a `From saves` section that links back to each post.
- **Add your own notes.** ISA writes only empty cells, so anything you type stays. Set
  `Research Status` yourself as you review.
<!-- /help -->

<!-- help:errors:research -->
#### Biz Research Log errors

| Symptom | Fix |
|---|---|
| The stage refuses to run | fill `business` in `config/research.json` |
| A value was dropped and listed in the staging queue | a select value needs a live option. Add the option in Notion, then run again |
| The dry run warns about `kind = none` | more than 5% of saves were neither brand nor lesson. Stop and decide before applying |
| A save stays `Routed` with `intel: none` in its notes | it was neither brand nor lesson. Clear the note to try it again |
| `--add-columns` stops on a column | a column of that name has another type. Rename or remove it |
<!-- /help -->

To change the prompt, copy `prompts/intel_v1.3.txt` into `config/prompts/` and edit it (see
[Configuration](#configuration)).

### Tier 2 flags

A reference for every Tier 2 flag.

```
isa run   --stage {route | knowledge | meals | research}
          --target <page name>  # knowledge only: the Knowledge Extract page to fold/rebuild
          --apply               # apply a staged result: a reviewed `knowledge` proposal, staged `meals` rows, or staged `research` replies
          --rebuild             # knowledge only: remove ISA's entries from a page, keep your text, reset its items to Routed; mutually exclusive with --apply and --tables
          --tables              # knowledge only: run just the table pass on --target
          --add-columns         # knowledge, meals, research: add the destination's Notion columns to a database you made
          --source-id <id>      # route: route this one item (e.g. a collection-less item); research: limit to these ids, comma-separated
          --accept-possible <ids>  # research --apply: merge these saves' possible matches into your rows
          --reroute             # route only: re-evaluate already-Routed items against the current routes.json
          --boundary-check      # route only: check each item against the pages' Boundary (--dry-run saves the moves, the live run replays them)
          --build-key           # route only: freeze the boundary-check answer key from live Notion (read-only)
          --evaluate            # route only: score the boundary check against the answer key (writes only a report)
          --yes                 # skip the confirmation: knowledge/meals/research --apply, knowledge --rebuild, knowledge/meals/research --add-columns
          --dry-run             # route: compute the plan, no writes (--reroute prints before/after counts, split by primary-topic vs order)
```

`route` also takes `--group` and `--limit`, as in [Running](#running).

## How it works

This section shows how one saved post moves through the pipeline. You do not need it to get started.

Notion holds all the state. Each post has a `status`. A run reads the status, does the next step
and writes the new status back. There is no separate queue or database, so a run can always be
resumed: running it again only picks up posts that still need work.

```mermaid
flowchart TD
    A["Imported"] -->|"extract = yes"| B["Queued"]
    B -->|"transcript and OCR"| C["Extracted"]
    C -->|"enrich (AI tags it)"| E["Tagged"]
    A -->|"extract = no: tag from collection"| E
    E -.->|"route"| F["Routed"]
    F -.->|"file it"| G["Distributed"]
    subgraph T2["Tier 2 (optional)"]
        F
        G
    end
```

Solid arrows are the Tier 1 archive. Dashed arrows are Tier 2, which is optional.

- **Extract path:** posts from collections you mark `extract=yes` get a transcript and OCR, then the AI tags them.
- **Deterministic path:** posts from collections marked `extract=no` are tagged straight from their collection. There is no transcript and no AI call.
- **Calibrate:** a one-time check per group. You review and lock the group's tag vocabulary before enrich runs.
- **Tier 2:** `route` picks a destination for a `Tagged` post. Then you run a stage by hand to file it there: Knowledge Extract, Meal Planning or Biz Research Log. See [Tier 2](#tier-2--destinations-optional).

`isa run` finds and imports your saves. Then a **sequencer** takes each group through the remaining
steps, one action at a time. In incremental mode, `--fresh` forces a new crawl so new posts are found.

## Repo layout

Where things live in the code, for people who want to change it.

```
cli/
  isa.py            parser, dispatch, tier-1 handlers
  destinations.py   route / knowledge / meals / research handlers
insta_save/
  config/           env, run, collections, tags
  adapters/         Notion client, Instagram session and crawl
  backends/         enrich backends
  engines/          OCR, transcript
  helpers/          model calls, observability, TUI, backup, prompt loader
  orchestrator/     pipeline, sequencer, run control
  stages/           ingest, discover, select, extract, calibrate, enrich, deterministic
  routing/          route stage, boundary check, evaluation, routes config
  destinations/
    shared.py             helpers every destination uses
    knowledge_extract/    knowledge stage
    recipes/              meals stage
    biz_research_log/     research stage
prompts/      shipped model prompts (override one in config/prompts/)
config/       your private config (gitignored): collections.json · tags.json · run.json ·
              routes.json · meals.json · research.json · prompts/ — only *.example.json is tracked
```

Tier 1 never imports Tier 2: `tests/test_tier_boundary.py` fails when code outside `routing/`,
`destinations/` and `cli/destinations.py` imports them, apart from three listed imports: the
sequencer's route step, and the CLI loading the handlers and the routes.

Private data (everything in `config/` except the `*.example.json` templates, `.env`,
`session_cookies.json`) is gitignored and never committed.

