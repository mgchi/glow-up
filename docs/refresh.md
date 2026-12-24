# Add-on: source refresh

This add-on writes a private digest of recent activity for one project, from
Slack, Linear, Notion, Granola and GitHub. Sessions in that project start with
it. It is off until you turn it on, and nothing of it loads before that.

It runs on Claude Code with a spend cap for each run. It is built to only read:
it can use any tool in its allow list, so list read tools only.

## Turn it on

1. Name the project that gets the digest, and what to follow on GitHub:

   ```sh
   glow-up config set refresh.project my-app
   glow-up config set refresh.github_repo owner/repository
   glow-up config set refresh.github_user your-login
   glow-up config set refresh.sources.slack.enabled false
   glow-up config set refresh.enabled true
   ```

   The last command puts the add-on's files in `~/.context-refresh/`.

2. Say in `~/.context-refresh/prompt.md` and the files of its `agents` folder
   what to gather. They are yours: an update leaves them alone.
3. Allow the read tools of each source, as `allow` and `deny` lists in
   `refresh.permissions` in the settings file, or in a `settings.json` in the
   refresh folder. Slack, Linear, Notion and Granola use MCP servers that Claude
   Code already has. GitHub uses the signed-in `gh`.
4. Run it, and put the same script on a schedule of your own:

   ```sh
   ~/.context-refresh/refresh.sh
   ```

A source you turn off needs no sign-in. One with no connector or permission
shows up as unavailable.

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

## Check it

`glow-up status` in the project shows the last run, the last full success and
each source's result. A session is told when a source fails, what to do about
it, and when the last full success is older than `refresh.stale_after_hours`.
The default fits a daily schedule. For another one, set it to your interval plus
some slack.

## Settings

`glow-up config show refresh` prints them.

| Setting | Default | Meaning |
| --- | --- | --- |
| `refresh.enabled` | false | Turn the refresh on |
| `refresh.project` | none | The registered project that gets the digest |
| `refresh.github_repo` | none | The `owner/repository` to read from GitHub |
| `refresh.github_user` | none | The GitHub user whose work to follow |
| `refresh.github_inventory_limit` | 2000 | The most open pull requests to list |
| `refresh.model` | sonnet | The model for the refresh and its gatherers |
| `refresh.stale_after_hours` | 26 | Hours after the last full success before a session is told |
| `refresh.bootstrap_days` | 14 | How many days back the first run starts |
| `refresh.max_window_days` | 7 | The most days one run reads from a source. Under a day more is read with them |
| `refresh.bootstrap_budget_usd` | 40 | The most US dollars for each run until one publishes |
| `refresh.incremental_budget_usd` | 10 | The most US dollars for each later run |
| `refresh.bootstrap_timeout` | 5400 | Seconds for the model in each run until one publishes, and as many again to mend files |
| `refresh.incremental_timeout` | 2400 | Seconds for the model in each later run, and as many again to mend files |
| `refresh.meeting_days` | 90 | Days to keep a meeting note, from the date its name starts with |
| `refresh.meeting_count` | 160 | The most meeting notes kept |
| `refresh.sources.<name>.enabled` | true | Read this source: `slack`, `linear`, `notion`, `granola` or `github` |
| `refresh.sources.<name>.mcp_server` | slack, linear-server, notion, granola | The MCP server for the source in Claude Code |
