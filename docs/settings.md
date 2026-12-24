# Settings

Nothing has to be set. To see and change what can be:

```sh
glow-up config show                  # each setting and its value
glow-up config show ask.timeout      # one of them, and what it takes
glow-up config set ask.timeout 900
glow-up config reset ask.timeout     # back to the default
```

A value you never set follows the default of the release you have, so an update
can move you to a newer model.

| Setting | Default | Meaning |
| --- | --- | --- |
| `capture_days` | 7 | Days to keep what you typed. A line can be saved for as long (1 to 30) |
| `ask.timeout` | 480 | Seconds to wait for a [second opinion](second-opinion.md) (1 to 3,600) |
| `ask.claude.model` | claude-fable-5-2 | The model that answers for Claude |
| `ask.claude.effort` | max | Its effort: `low`, `medium`, `high`, `xhigh` or `max` |
| `ask.codex.model` | gpt-6.3-astra | The model that answers for Codex |
| `ask.codex.effort` | max | Its effort |

The [source refresh](refresh.md) has settings of its own.

## The settings file

`~/.config/agent-context/settings.json` holds what you set, your projects and
two fields that you change by hand:

| Field | Meaning |
| --- | --- |
| `context_root` | The folder of your notes and saved lines. `~/context` by default |
| `orchestration_exclusions` | Repositories that run a workflow of their own, each by the full path of its `.git` folder. Sessions there get only what holds for every project, and the guard |

An entry that Glow Up cannot use is left out, and `glow-up status` says why. It
never stops a session.

## Projects

`glow-up project add` writes a project's `slug`, `roots` and `common_dirs`. These
fields are yours to add. Each path is a full one:

| Field | Meaning |
| --- | --- |
| `context_dir` | Where the project's notes are, when that is not `workspaces/<slug>` in the context folder |
| `context_sources` | More files that each session starts with, up to 8,000 characters of each |
| `topic_sources`, `topic_dirs` | Files, and folders of Markdown files, that a session gets the names of |
| `privacy_roots` | More folders the [guard](privacy.md) takes for private |
| `advisers` | `true` when the agent should ask for a second opinion before a decision that is hard to undo. `glow-up project add <slug> --advisers on` sets it |
| `adviser_overrides` | Another model or effort for this project, such as `{"codex": {"effort": "high"}}` |
