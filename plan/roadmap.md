---
title: Roadmap & Backlog
kicker: AI/ML Signal · roadmap
lede: What is being built now, what comes next, and every item deliberately left for later. One backlog, so there is nothing to reconcile.
footer: Roadmap · the only backlog in this system. Personal telemetry stays in the private Control Hub; this page is public-safe.
updated: 2026-10-14
---

<!--
Carried verbatim from the retired Roadmap.json. Its key names (`now`, `milestones`,
`backlog`, `livePlan`, `origin`) and the Claude Design round-trip describe that file;
here they are the NOW milestone, the other milestones, # Backlog, Live plan and Origin.

Content source for the Roadmap & Backlog page. Edit this; ask Claude Design to refresh the
design from it. THIS FILE IS THE ONLY BACKLOG. Anything deferred, discussed and dropped,
or promised for later belongs here and nowhere else — a second backlog drifts, and then
neither is true. Structure: `now` is the milestone being built (its detailed plan lives in
Plan & Progress); `milestones` are what comes after, each with binary exit criteria;
`backlog` is everything not yet scheduled, grouped by kind. A milestone's `livePlan` links
to its detailed plan once that milestone becomes current — until then it states when it
will exist, because M2 and M3 are shaped by what M1 teaches and writing them now would be
fiction. Every backlog item carries `origin`: where the item came from, so a future reader
can tell a considered deferral from a stray idea.
-->

# Where this is going

Two systems are converging into one. The **AI Weekly News Digest** still runs as a scheduled cloud task, with 91 tiered sources and a reader. The **AI/ML Signal System** now reads, writes and checks its own edition, and is built to publish every Friday at 19:00 Pacific beside it; the Friday job and the capture import are built, and switching them on is Varun's step. The pivot is to move the Digest's job onto the Signal System's engine, hosted, and the old digest keeps running until Varun decides to retire it.

**Cadence is weekly, and that is a decision rather than a default.** A daily brief optimises for missing nothing, and what it produces is a queue — the reason the previous daily digest was retired despite working as designed. Monthly is too slow to be useful in a field that moves weekly. **Reading and judging are separate clocks.** Reading is mostly deterministic and costs little, while judgement is what costs money, so judgement happens once a week; today Reader runs as the first stage of the weekly job, and a separate continuous read stays a design for later.

> **Sunset criterion**
>
> **The old Digest retires on a criterion, not a date:** when M3 has run clean for two to three consecutive weeks: every edition published, and every draft change it opened passing the grounding gate. Not feature parity — M2 alone replaces the debrief but not the old Digest's predictions and drafts, so switching off earlier costs a Friday read.

# M1 · Reading and writing, hosted

- **Status:** NOW
- **One line:** Reader and Framer live on Railway, both gated, producing the weekly debrief at a URL.
- **Why:** The first milestone that is a system rather than a store. Reader alone fills a database nobody can see; a milestone whose exit criterion is invisible is a weak one. Two agents, two gates, one page.
- **Also includes:** The shared-plumbing extraction (`agents/budget.py`, `agents/llm.py`) sits inside M1 rather than in the backlog — Reader is the cost breaker's second caller, which is exactly when it should be extracted.
- **Plan:** [Detailed plan](/plan)

# M2 · Two voices, one ledger

- **Status:** NEXT
- **One line:** Thought Leadership agent: predictions, and what named people actually said.
- **Why:** This is the half of the old Digest that has no equivalent in the Signal System, and it carries the sharpest reuse in the whole pivot — the quote check is the span check already built, pointed at a different document.
- **Depends on:** M1 — needs Reader's verified pool and the hosted store
- **Live plan:** arrives when M1 completes — M2's plan is shaped by what M1 teaches. Writing it now would be fiction, and slipped or newly-discovered M1 items land here first.

### Scope

- **Concept triage, first.** Before this milestone's plan is written, run `build-plan-concepts` against the shared backlog in `Knowledge Hub/AI-Concepts.html`: a verdict for this project on every open concept, and each adopted one becomes a row in the plan, named by its backlog id.
- **Thought Leadership agent.** Reads the week's verified pool from Reader; writes ranked predictions and a leaders section.
- **Quote fidelity as a hard gate.** Every quote attributed to a named person must be a literal substring of the excerpt fetched from that source. This is `span_found` unchanged. It turns the house rule “quote, never paraphrase” from an instruction into a check — and instructions have already been shown not to hold.
- **Truncation honesty.** A quote discovered through a search index rather than fetched is marked truncated and linked out. Deterministic.
- **Falsifiability as a hard gate.** Every prediction carries a stated falsification condition and a resolution date. Both checkable in code with no model.
- **The resolution ledger.** Three states — **Hit**, **Miss**, **Expired-unresolved**. Kept deliberately simple for this milestone: the weekly run looks for predictions that have come true and marks them Hit, resurrecting from Archive if needed. The rest is handled at the resolution date.
- **Archive surface.** Published and rejected content, expired and pushed-out predictions.

### Exit

- Predictions and the leaders section render on the hosted page
- Every leader quote passes the substring gate against its stored excerpt
- Every prediction carries a falsification condition and a resolution date, verified in code
- The ledger exists, holds its first entry, and all three states are reachable
- The story video's M2 chapter is written from this milestone's plan, approved, and live on the Product page

### Not in

- Distinguishing *not yet* from *never* for an unresolved prediction — in the backlog, revisited after the ledger has real entries
- Prediction originality scoring, which is subjective and stays reported

# M3 · From signal to a review-ready change

- **Status:** LATER
- **One line:** Reads your repository and your roadmap, matches the week's item to the right roadmap item, and drafts the change as a draft pull request for an engineer to review and ship.
- **Why:** The highest hallucination risk in the system, which is why it comes after trust is built — and the first agent whose steps genuinely cannot be written in advance, so it is the one place an agent loop earns its keep. An item only matters once it is tied to work a team already plans, so the output is a change an engineer can review, not one more thing to read.
- **Depends on:** M2 — and on several weeks of real editions existing
- **Live plan:** arrives when M2 completes — Same reason as M2. A plan written three milestones ahead is a guess wearing a schedule.

### Scope

- **Concept triage, first.** Before this milestone's plan is written, run `build-plan-concepts` against the shared backlog in `Knowledge Hub/AI-Concepts.html`: a verdict for this project on every open concept, and each adopted one becomes a row in the plan, named by its backlog id.
- **The agent, on the Claude Agent SDK.** Real tool use over a repository it has not seen, with Read, Grep and Glob scoped to declared paths. The only agent here that gets a loop; every other one is a pipeline.
- **A roadmap input.** A file in the configured repository that says what the team plans to build; its format is decided in the M3 plan, not here.
- **A match step.** From the week's edition item to the right roadmap item, with the reason written down. No match is a result, not a failure.
- **A draft pull request.** The system never merges it and never pushes to a default branch; it opens the change only on a branch the configured repository allows, for an engineer to review and ship.
- **Repo grounding as a hard gate, with no model involved.** Every named file path exists, every named symbol appears in it, every command parses. Deterministic, and applied to the draft pull request and to the homework alike.
- **Homework as the fallback.** When no roadmap item matches, the output is the Coach's exercise as before: a *How it Works* sub-tab and *Open Exercises* with a gear for the repository setting, each tile with a status dropdown (To Start / In Progress / Complete), a learning goal, an estimated duration of **60 minutes or less** and steps detailed enough to paste into a fresh chat, with time logged when status moves and minutes recorded at close.
- **Spend and scope enforced by SDK hooks** — the reserve re-checked before every tool call, path allowlist as a permission rule. A loop has no natural cost bound, so it gets a turn cap the pipelines do not need.

### Exit

- A draft pull request from a real edition item lands in a configured test repository, and every path, symbol and command in it passes the grounding gate
- A human reviews it
- Homework still lands in Practice when nothing matches, with the status dropdown and time logging working and estimated-versus-actual recorded
- The story video's M3 chapter is written from this milestone's plan, approved, and live on the Product page

### Not in

- Auto-merge, or any write outside the allowed branch
- Prior-art reconciliation — same repo access, opposite question; backlog
- Completion rate as a target. It is a diagnostic only: a completion rate you optimise for is a generator that writes easy homework.

# After M3

**Control Hub** and **Tuner** both need weeks of real editions before they have anything to work with — a dashboard over two days of data shows nothing, and a model that learns your taste needs your taste expressed more than twice. They are not deprioritised; they are blocked, and the thing that unblocks them is the system running.

# Backlog

Every item here was deliberately deferred, with a reason. `origin` says where it came from so a later reader can tell a considered decision from a passing idea.

## Eval & correctness

### bk-config-contract · Assert the config/code contract in the structural gate

- **Size:** S
- **Origin:** Sep-17-2026 — found by a pre-commit check, after the break had already been committed to disk

Renaming two keys in `config/profile.json` for the weekly pivot broke the Framer: three call sites still indexed the old names and raised `KeyError` on the first real run. **The offline gate stayed green the whole time**, because both call sites sit on API paths that `--no-api` never reaches. **The check is trivial and free:** every `profile[...]` and `preferences[...]` key the code indexes must exist in `profile.json` — a regex over the source against the loaded config, no model, no API. It belongs in `run_structural` beside the coverage check. **The lesson is the more useful part:** “nothing changed behaviourally” was true of the code and false of the system, because the config the code reads is part of the system. A gate that only exercises the free paths will certify a broken run as green.

### bk-corroboration-labels · Hand labels for Reader's provenance and corroboration

- **Size:** M
- **Origin:** Sep-17-2026 — cut from M1 deliberately, not forgotten

Reader judges whether an item has a primary source and independent corroboration. That judgement is model-made and could be graded against hand labels, the way the Framer's is. **It was cut from M1 because Reader's failures are visible:** a weak item that clears the bar shows up in the edition and gets caught by the reader in seconds. A machine eval earns its cost where failure is *silent*, which is why the Framer has one and why dedup keeps its golden set. **Revisit when either is true:** weak items start reaching editions faster than they are noticed, or Reader's judgement starts gating something automatic. Until then the existing digest is the precedent — no machine eval, and it performs well, because its reader is its eval.

### bk-two-call · Two-call grading: enumerate blind, then judge

- **Size:** M
- **Origin:** Sep-15-2026 — measured defect, fix designed and parked

The faithfulness grader misses a planted fabrication roughly one run in three, because it enumerates the *source's* sentences instead of the writing's. Fix is structural, not instructional: call 1 lists claims with the excerpt withheld entirely, so there is nothing to copy from; call 2 judges that list against the excerpt. Roughly cost-neutral — one more call against a payload that shrank by two thirds when interpretation stopped being sent. **Guarantees the right sentences get judged, not that they get judged correctly.**

### bk-negative-02 · negative-02 — an omission case

- **Size:** S
- **Origin:** Sep-15-2026 — named as the residual the code cannot reach

A non-numeric fact parked in `interpretation`, where the numeric detector cannot see it. The one hole the split leaves open.

### bk-retry · Bounded retry on a lifted claim

- **Size:** S
- **Origin:** Sep-15-2026 — trigger identified, deliberately not threshold-fitted

`lifted_claims` fired zero times in 75 claims on the clean day and fired on the unit carrying the plant exactly when the plant was missed. It detects the behaviour reliably but does not predict the outcome — a lifted verdict can still be correct, and one was. That earns a retry, not a gate: re-deriving a verdict read off the wrong document costs $0.008, while failing a build on it would fail correct runs. **Rule: any lift on a unit retries that unit, once.** Rests on n=1 for the event it fires on, so it ships with more negative cases, not before them. **Built 2026-10-20** with three more negative cases (`data/evals/negative/`); it has not yet fired on a missed plant, so its effect is unproven (`data/evals/runs/2026-10-20-bk-retry/README.md`).

### bk-usefulness · Calibrate the usefulness rubric against real thumbs

- **Size:** M
- **Origin:** Sep-16-2026 — unlocked by the pivot

The usefulness score has been reported and never gated because there was nothing to calibrate it against. Thumbs-up and thumbs-down on the Weekly Digest tab is the first real label. Until the rubric agrees with the thumbs, it stays soft. **Also here since 2026-12-13:** the style row's usefulness judge and its before-and-after golden run, which need the same thumbs to be calibrated against (they were moved out of M1's style row so it could close; Varun may reverse that).

### bk-miss-vs-notyet · Distinguish *not yet* from *never* for predictions

- **Size:** M
- **Origin:** Sep-16-2026 — explicitly deferred out of M2

The hard case in prediction scoring. Handled for now by the resolution date and a third state, **Expired-unresolved**, which is honest about a claim that was not falsifiable enough to score. Revisit once the ledger holds real entries. **The trap this avoids:** marking only Hits guarantees the track record looks good, and a hidden miss makes it worthless.

### bk-citation-gate · Improve the citation gate and measure it again

- **Size:** M
- **Origin:** Oct-26-2026 — Run 4 trial: caught 19 of 20 planted fabrications but raised 58 false alarms to the claim gate's 5

Built and switchable (`GATE=citations`) but not the default. Three improvements named by the trial: verify only the factual clause of each sentence, cite headlines too, and use a stronger verifier. It found 10 real unsupported statements on the W43 text, so it may catch what the claim gate's split misses; it switches only if it beats the claim gate on the same inputs.

## Agents & capability

### bk-prior-art · Prior-art reconciliation

- **Size:** M
- **Origin:** carried from the pre-pivot plan (Phase 8)

Same repo access as grounding, opposite question: grounding asks *where would this fit*, reconciliation asks *have I already built it*. Recall-biased on purpose — a wrong suppression is invisible and a wrong offer costs minutes. States are none / partial / already built, and **built is terminal**: the exercise retires with a pointer to the code rather than carrying a status.

### bk-tuner · Tuner — learning from feedback

- **Size:** L
- **Origin:** Sep-16-2026 — scope deliberately kept high level and minimal

Takes the thumbs and the free-form Noise feedback and recalibrates the other agents. Carries two concepts nothing else in the plan covers: **credit assignment** (which agent caused a bad edition) and the **anti-echo-chamber guardrail** (a minimum share of items outside established priors, gating the Tuner's recommendations rather than the content). **Worth knowing:** this is also the only place in the pivot where reinforcement learning lives, so deferring it defers a stated focus area.

### bk-control-hub · Control Hub

- **Size:** L
- **Origin:** in the pivot document; blocked on data

GitHub status counts, per-agent metrics, pending actions and actions taken, a feedback form that routes to the agent or workflow it concerns, and a new-feature form that writes to this backlog. Needs weeks of editions before the metrics mean anything.

### bk-feeds · RSS/Atom polling for the tiered domains

- **Size:** S
- **Origin:** Sep-16-2026 — M1 if trivial, here if not

Most of the 91 domains publish feeds. Polling one is cheap and deterministic, and it is the closest thing to an event trigger a newsroom offers — webhooks effectively do not exist in this space. `/add-news` is the genuinely event-driven path and fetches immediately. **Partly done:** Reader polls nine feeds on every weekly run (arXiv, Hugging Face Papers, the GitHub changelog, the MCP blog, OpenAI, DeepMind, Latent Space, Import AI and the Hacker News front page); what is left is the labs and newsletters for which no feed address has been verified (Anthropic, Meta AI, Mistral, Qwen, DeepSeek, Moonshot, NVIDIA, The Batch), and the 91-domain list the plan cites is not in the repository.


### bk-style-capture-unattended · Capture style emails automatically, while the Mac is closed

- **Size:** M
- **Origin:** Oct-11-2026 — the email path chosen for now is interactive

`/AGI-add-news-style-email` runs in a Claude session, because an email connector belongs to Claude sessions and not to the Railway app. The unattended version is a dedicated capture address: Varun forwards a newsletter, an inbound-email service turns it into a request to the Railway app, and the weekly run folds it into the style guide behind an automatic gate (the golden case still passes faithfulness and usefulness does not drop). **It sees only what he forwards**, which is why it beats giving the app read access to his whole mailbox.

## Platform & cost

### bk-tokens-css · tokens.css and a local build step

- **Size:** M
- **Origin:** Sep-15-2026 — friction hit repeatedly in one session

Today every JSON edit needs a round-trip through Claude Design to regenerate the page, because only Design knows the styling. Extracting `tokens.css` and a local renderer makes a one-character change one command. The round-trip has already caused one stale-number regeneration.

### bk-mcp · MCP as Reader's fetch layer

- **Size:** M
- **Origin:** Sep-16-2026 — the one concept the pivot leaves uncovered

Nothing in the current plan uses MCP, which makes it the only entry in the concepts reference that stays purely theoretical. Reader fetching sources through an MCP server rather than bespoke HTTP is a small, real use with a natural boundary.

### bk-facade-removal · Point the eval harness at budget and llm directly, and delete the façade

- **Size:** S
- **Origin:** Sep-20-2026 — created deliberately during the row 6 extraction, as the cost of not breaking the harness

`agents/framer.py` re-exports twelve names purely so `run_evals.py` can keep reaching them through `framer.X`. That is why the file only went 826 to 797 lines while losing an entire concern. The shim was the right call at the time: every one of those twelve call sites is on an API path, so removing them without it would have broken the paid run while `--no-api` stayed green, which is exactly how the last config break hid. **It is still debt.** Two modules now own the plumbing and a third pretends to, so a reader cannot tell from `framer.py` which names are its own. Repoint the harness's imports and the twelve aliases delete themselves.

### bk-railway-iac · Manage the Railway project as code

- **Size:** M
- **Origin:** Oct-14-2026 — deferred when `railway.toml` was retired

The healthcheck path now lives only in Railway's service settings, so a change to it leaves no trace in the repo. Railway's replacement for config files is `.railway/railway.ts`, which describes the whole project and deletes on apply anything it omits, the database included. Adopt it when there is more than one setting to keep, starting from `railway config pull` rather than `railway config migrate`, and review every `railway config plan` before an apply.

### bk-sdk-upgrade · Upgrade the Anthropic SDK deliberately

- **Size:** S
- **Origin:** Oct-30-2026 — the first scheduled Friday run stopped because Railway's rebuild installed `anthropic` 2.x, which has no `temperature` argument

`requirements.txt` is now pinned to `anthropic==0.121.0`, the version the suite and every paid run so far used. Moving to 2.3.0 or later is its own change: take `temperature=0` out of the calls in `agents/dedupe.py`, `agents/framer.py` and `agents/citegate.py` (and the notes beside them), check the cheap grader still answers the same on the golden cases, run the whole suite on the new version, and only then change the pin. Do it on a weekday, not on a Friday before a scheduled run.

### bk-empty-composer-reply · Retry the composing call once when its reply has no stories (closed in 50ec01d)

- **Size:** S
- **Origin:** Nov-07-2026 — the second scheduled run (2026-W46) stopped in the gates because the composing pass's first answer was 120 tokens of empty fields

Closed Nov-08-2026 in `50ec01d`. `composer.compose_with_revision` (the default `GATE=claims` path) now detects a reply with no stories or no thread, essay or closing text, asks once more under the `composing-retry` phase, and on a second empty reply raises `EmptyComposerReply`, which fails the framer stage (not the gates) so a resume composes again. The cited writer already re-asked an answer that hardly cites; it now also fails the framer stage after two answers with no sections. This item first blamed the cited writer; the run used `GATE=claims`, so the empty answer came from the claims composer, whose revise step then spent a call on an empty draft.

### bk-failure-alert · Tell Varun when the Friday run fails for good

- **Size:** S
- **Origin:** Nov-08-2026 — Run 10, step 3e: a final failure should reach Varun by email, and this app has no outbound mail path

The scheduled job now ends a final failure with one log line carrying the week, the failed stage, the named reason and the exact resume command (`weekly.failure_line`), and Railway's log is the only place the line appears, and since 2026-12-13 `/health` also carries `last_run` (week, attempt, status, failed stage, a short named reason, when), which is the free half of this item. Nobody is emailed. A sender needs a decision first: which provider, where its key lives (a Railway variable, which this repo does not set), and whether the alert may also carry the stage line's first 500 characters of the model's reply. Once it exists, `weekly._scheduled` calls it where it now writes `failure_line`, and `tests/test_resilience.py` gets a test that the message is sent once and never on success.

## Product feature backlog

### bk-email-summary · An email summary of each edition

- **Size:** S
- **Origin:** Oct-25-2026 — Varun, at the go-live decision: "an email summary will be nice to have and can be pushed to M2"

The website is the edition. A short email on Friday evening (the opening thread, the story headlines with links, and a link to the page) would bring the reader to it, the way the old digest's email does today. Candidate for M2 triage.

### bk-pfb · This is the only product feature backlog

- **Size:** —
- **Origin:** Sep-16-2026 — resolved to a single source of truth

Feature requests raised in the Control Hub land here. They do not live in the Archive tab, and the Archive tab holds content and predictions only. Two backlogs drift, and then neither is true.
