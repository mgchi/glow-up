# Optional source refresh

Source refresh builds a private digest of recent activity for one project,
from Slack, Linear, Notion, Granola and GitHub. It is off by default. It runs
on Claude Code, uses the model named in `refresh.model` and has a spend cap
for each run.

The refresh is built to read only. It can use any tool in its allow list, so
list read tools only. Installing Glow Up never sends a message or changes
anything in a connected service.

## Turning it on

1. Edit the templates in the refresh folder, `~/.context-refresh/` by default,
   so they say what to gather.
2. Pick the project that gets the digest and the sources to read:

   ```sh
   glow-up config set refresh.project my-project
   glow-up config set refresh.sources.slack.enabled false
   glow-up config set refresh.github_repo owner/repository
   glow-up config set refresh.github_user your-login
   ```

3. Give each selected source read access. Slack, Linear, Notion and Granola
   use MCP servers already registered in Claude Code. GitHub uses the signed-in
   `gh` CLI. List the read tools you allow in `refresh.permissions` in the
   settings file, as `allow` and `deny` lists, or in the refresh folder's own
   `settings.json`.
4. Turn it on and run it:

   ```sh
   glow-up config set refresh.enabled true
   ~/.context-refresh/refresh.sh
   ```

5. Schedule `~/.context-refresh/refresh.sh` yourself. The daily cleanup job is
   separate and does not run the refresh.

A source you turn off needs no credentials. A missing connector or permission
shows up as unavailable. [Settings](settings.md) lists every `refresh` key
with its default.

## What a run does

- The first run starts `refresh.bootstrap_days` back. Each run reads at most
  `refresh.max_window_days` per source, oldest first, and what is left over too
  when it is under a day. Run it again to catch up sooner. On a weekly schedule
  set the limit to 14 or more: with 7, a run has no days to spare for the ones
  the first run left over or a missed week.
- Each run updates the digest from the sources it read. A source that finishes
  with news also leaves dated notes in `source-updates/`. One that had news and
  left no note is read again for the same days.
- If a source fails, hits a limit or is still catching up, the digest moves on
  with the others. The model is told to keep what the digest already says from
  that source, and no project or customer file leaves the digest until every
  source is read to date. A source that never gave anything holds nothing back.
- A meeting note leaves `refresh.meeting_days` after the date its name starts
  with, unless another file of the digest links to it. At most
  `refresh.meeting_count` stay, the newest first, and fewer when the digest
  nears its most of 280 files or 2 MB. A note of yours whose name starts with
  no date stays while there is room. The run prints the names of the files that
  left, with those of the project and customer files the model retired.
- If a file the run wrote breaks a rule, such as a size cap or a link to a
  file that is not there, the model gets one more pass to mend it. If that
  pass stops early or leaves a rule broken, the run prints the names of the
  files and publishes nothing: the digest stays as it was and the next run
  reads the same days again. A new meeting note gets that pass too when it
  would leave at once, because its date is older than the days the run read or
  because links hold older notes in its place. If the pass does not help, the
  note leaves and the run goes on.
- The caps are 80 lines for `brief.md`, 300 for `inbox.md`, 200 for the sources
  the run found, 150 for any other file, 24,000 bytes for each of them, 40
  files in `projects` and 60 in `customers`. A file or folder that you made
  larger may stay as large as it is. The run keeps it up to date and puts what
  does not fit in other files. Only the inbox is worked off at any size.
- The runner dates the notes it verified and protects the pinned section of
  `sources.md` from model edits.

## Checking it

```sh
glow-up status --cwd /path/to/project
```

For the refresh project this shows the latest attempt, the last full success,
its age in hours and each source's result. The session briefing names failed
sources and the next step. `status` warns once the last full success is older
than `refresh.stale_after_hours`, which fits a daily schedule with two hours of
slack. For another schedule, set it to your interval plus some slack.
