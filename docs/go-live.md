# Go live: the Friday job in Railway

What you do, in order. Nothing here has been done for you: the repository only holds the entrypoint and these steps.

## What the job is

`python -m agents.weekly --scheduled` runs the whole weekly edition (Reader, Framer, gates, publish) for the week that starts on the Monday after the Friday it runs on. It is built to be started by a cron that fires twice and to do the right thing both times:

- It runs **only** when the Pacific clock says Friday, 19:00 to 19:59. Railway cron is in UTC, so you give it two entries, Saturday 02:00 and Saturday 03:00 UTC. Whichever side of daylight saving the year is on, exactly one of them is Friday 19:00 Pacific; the other one prints `outside Friday 19:00 to 19:59 Pacific; nothing done` and exits 0. (Summer: 02:00 UTC. Winter: 03:00 UTC.)
- It is **idempotent**. If the week already has a published edition it prints `already published` and exits 0 without a database write, a model call or a fetch.
- It **resumes**. Every stage is checkpointed; if a run died after the Reader, the next run in the window starts at the Framer and does not pay for the Reader again. A week whose gates failed is a failed stage, and the next run retries it.
- It writes **one status line** to the log:
  - `scheduled: 2026-W46 published (2026-W46, from reader) at 2026-11-14 02:41 UTC; stages reader, framer, gates, publish`
  - `scheduled: 2026-W46 is already published (2026-11-14 02:41 UTC); nothing done`
  - `scheduled: 2026-W46 stopped: <reason>` (exit code 1)
- It takes no other option; it works out the week itself.
- **The key is the week after the Friday.** The edition is keyed by the ISO week of the Monday that follows the Pacific Friday it runs on (Friday 2026-10-30 is `2026-W45`, Friday 2026-11-06 is `2026-W46`), because a Friday edition is the one a reader opens at the start of the next week and so no Friday's key can ever be the week it falls in. The key is only a name: the Reader's window is the eight days ending at the moment the job runs, and the brief's date is that day, never the key's Monday. A story already in a published edition is not offered again, even though the window reaches back over the last days of the edition before it.

`/health` shows the result from outside: `"last_edition": {"week": "2026-W45", "published_at": "2026-10-31T02:41:07Z"}` for the first Friday. Until then it shows Edition 02, `2026-W44`.

`/health` also carries `last_run` (Run 13), what the newest run did: `{"week": "2026-W50", "attempt": "2026-W50", "status": "failed", "stage": "reader", "reason": "ModelRejected (HTTP 400)", "at": "2026-12-05T03:02:25Z"}`. `status` is `published`, `failed` or `running`; `reason` is only the exception's type name and, for a rejected request, its HTTP status, never a message, so a failed Friday is visible from outside without Railway's log. It is `null` when the database does not answer.

## Steps in Railway

1. **Create the service.** In the project that holds the web service and Postgres: New, then Service from the same GitHub repository, branch `main`. Name it `weekly-edition`.
2. **Make it a Cron service.** Service Settings, Deploy: set **Custom Start Command** to
   ```
   python -m agents.weekly --scheduled
   ```
   (The repository's `Procfile` starts the web server; the start command here replaces it for this service only. The same build applies.)
3. **Set the schedule.** Service Settings, Deploy, **Cron Schedule**:
   ```
   0 2,3 * * 6
   ```
   That is 02:00 and 03:00 UTC on Saturdays (cron day 6).
4. **Set the variables, by reference where Railway offers it.** Only these two are needed:
   - `DATABASE_URL`: the reference to the Postgres service's private URL (`${{Postgres.DATABASE_URL}}`), the same value the web service uses.
   - `ANTHROPIC_API_KEY`: the same key as the web service (reference it from the web service, `${{<web service>.ANTHROPIC_API_KEY}}`, or paste it once).

   Do **not** set `ADD_NEWS_TOKEN` or `VOTE_SALT` here; they belong to the web service. (`ADD_NEWS_TOKEN` is set on the web service as of 2026-10-26.) `GATE` is optional and defaults to `claims`, the gate this system ships with.
5. **Deploy it.** The service builds and then waits for its schedule. It does not run on deploy.

## Trigger one run by hand

The scheduled entrypoint refuses to run outside Friday 19:00 Pacific, on purpose, so a hand-started run uses the plain command, which does the same work for the current week and resumes the same checkpoints:

- From your laptop, with the tunnel open (`railway connect Postgres --tunnel-only --port 15432` in another terminal and the API key in `.env`):
  ```
  .venv/bin/python -m agents.weekly
  ```
  Add `--status` to see every attempt at the week without any model call.
- Or, to exercise the Railway service itself, redeploy or run it from the dashboard during the Friday hour (what Railway offers for a cron service is its own; outside the hour the job does nothing by design).

A stage that fails is resumed once by the job itself, five minutes later, if that is still inside the Friday hour and within the ledger and the run's $4 (a gates failure, a ledger stop and a held stage are not). If it fails again the job's last log line reads `scheduled: ... FAILED at stage ...` with the reason and the exact resume command; nobody is emailed (`bk-failure-alert`). Read the reason, fix it if it needs fixing, and run that command by hand; it resumes where the stopped run left off.

## What success looks like

Within about 15 minutes of Friday 19:00 Pacific (the first one is Friday 2026-10-30):

1. The service log has the line `scheduled: 2026-Wnn published (...)` and the deployment shows as completed (exit 0).
2. `https://aiml-signal-system-production.up.railway.app/health` shows `last_edition.week` as the ISO week of the Monday after that Friday (`2026-W45` the first time), and `published_at` a few minutes after 02:00 (summer) or 03:00 (winter) UTC.
3. `/weekly-digest` shows the new edition at the top of the archive.
4. For the first four editions, `/weekly-digest/review` lists what the claim gate held, removed or rewrote. Each run costs about $1.30 to $1.80; the month's ceiling is $40 and the stop line is $35.

The second cron entry of the same night (or any rerun) logs `outside ... nothing done` or `already published` and changes nothing.

## What stays on until you decide

The old scheduled Weekly Digest keeps running in parallel. Switching it off, the story video and the citation gate are separate decisions.

Saved links reach the app as you save them: `/AGI-add-news` posts each link to `/add-news/batch` at capture time, so by Friday they are already candidates. The 18:30 scheduled task that was planned is not used. How it works is in [capture-import.md](capture-import.md).
