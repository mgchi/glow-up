# Glow Up

[![Checks](https://github.com/mgchi/glow-up/actions/workflows/ci.yml/badge.svg)](https://github.com/mgchi/glow-up/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Tell your coding agent something once. Every later session knows it, in Claude
Code and in Codex.

![One session is told to start commit messages with a prefix. A new session does it.](docs/demo.svg)

A new session knows nothing of the last one. Glow Up saves what you state, in
your own words, and each session starts with it. It also refuses a call that
would send a credential or your private notes off your computer. Everything
stays in files you own, with no account and no server.

## Install

You need Git, [uv](https://docs.astral.sh/uv/getting-started/installation/)
and Claude Code or Codex, on macOS or Linux.

```sh
git clone https://github.com/mgchi/glow-up.git
./glow-up/install
```

Restart your agent sessions. Codex asks you once to approve the hooks: open
`/hooks` there.

## Use it

Say what should last, such as "I prefer small pull requests" or "We decided to
keep one worker queue." The agent saves your line for this project, or for
every project if you say so. The next session starts with it.

For more than a line, write Markdown in
`~/context/workspaces/<project>/context.md`. Sessions in that project start
with it. `~/context/local/personal.md` does the same for every project.

## What it does

- **Carries over what you state.** Glow Up saves a line only when you typed it,
  and keeps your words. The worktrees of a repository share its lines.
  [What carries over](docs/memory.md)
- **Guards what leaves.** Before a call uploads, posts, commits or pushes, a
  hook looks for credentials, private files and passages of your notes. It
  lowers the risk of a leak and cannot rule one out. [Privacy](docs/privacy.md)
- **Asks another model.** Add the line `team: both` to a prompt, and the agent
  asks Claude and Codex before it settles its answer.
  [Second opinion](docs/second-opinion.md)
- **Stays small.** CI checks [budgets](docs/scope.md) for the size of the code,
  the wait for a tool call and the tokens of a session.

## Commands

| Command | What it does |
| --- | --- |
| `glow-up status` | Show what is saved, what a session starts with, and anything to fix |
| `glow-up remember "<line>"` | Save a line you typed. Your agent runs this for you |
| `glow-up forget <key>` | Drop a saved line |
| `glow-up project list` | List projects. `add` and `remove` change the list |
| `glow-up ask both "<question>"` | Get a second opinion |
| `glow-up config show` | Show the settings. `set` and `reset` change one |
| `glow-up update` | Get the newest release |
| `glow-up uninstall` | Show what removal would change. `--apply` removes Glow Up |

If your shell cannot find `glow-up`, run `~/.local/bin/glow-up`.

## Does it help?

We told one Claude Code session something and gave the next one a task where it
mattered. Statements followed:

| Model | Claude Code's own memory | With Glow Up added |
| --- | --- | --- |
| Opus 5.6 | 25 of 30 | 30 of 30 |
| Haiku 5.5 | 54 of 90 | 84 of 90 |

Sessions took no longer and cost no more. [How we tested](evals/README.md)

## Update

```sh
glow-up update
```

This pulls your clone, installs it and prints what changed. Your settings,
notes and saved lines carry over from every earlier release. Restart your agent
sessions afterward.

## More

- [Install, update, uninstall](docs/install.md) and [settings](docs/settings.md)
- Add-ons: [source refresh](docs/refresh.md) and
  [long Conductor turns](docs/conductor-turn-limit.md)
- Guides: [preferences in Claude Code](docs/remember-preferences.md),
  [Codex trust prompts](docs/codex-trust-prompt.md) and
  [other memory options](docs/compare.md)
- [Changelog](CHANGELOG.md), [contributing](CONTRIBUTING.md) and
  [security](SECURITY.md)

[MIT](LICENSE) licensed. Ask questions in
[Discussions](https://github.com/mgchi/glow-up/discussions).
