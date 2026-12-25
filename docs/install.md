# Install, update, uninstall

## Install

```sh
git clone https://github.com/mgchi/glow-up.git
./glow-up/install
```

Glow Up needs Git and
[uv](https://docs.astral.sh/uv/getting-started/installation/), which brings
Python 3.14. It installs no Python packages. The installer writes:

- The program in `~/.local/share/agent-context/`, and the commands `glow-up`
  and `agent-context` in `~/.local/bin/`. They are the same command.
- Hooks for session start, prompts and tool calls in `~/.claude/settings.json`
  and `~/.codex/hooks.json`, beside the ones you have. Claude Code gets one for
  the end of a turn too, for [long Conductor turns](conductor-turn-limit.md).
- `hooks = true` in `~/.codex/config.toml`, unless you turned hooks off there.
- Its settings in `~/.config/agent-context/`.

It backs up each of your files before it changes one, and running it again
changes nothing. To try it without touching your setup, give it another home
folder: `./install --home /tmp/try-glow-up`.

Keep the clone. `glow-up update` pulls it. If you move it, run `./install` in
its new place.

## Update

```sh
glow-up update
```

It pulls the clone, installs the newest release and prints that release's
changelog entry. Settings, notes and saved lines from every earlier release
carry over. Restart your agent sessions afterward: a session keeps the text it
started with.

If Git cannot pull, the command shows what Git said. If the command itself does
not start, such as after a Python upgrade, run `git pull` and `./install` in the
clone. That also repairs a broken Python environment, and finishes an install that
was stopped halfway.

## Check that it works

`glow-up status` says when Claude Code and Codex last started a session with
Glow Up, what is saved for the folder you are in, and anything to fix.

- **Codex shows no session.** Approve the hooks in `/hooks`. Codex skips a hook
  until you do.
- **`glow-up` is not found.** Run `~/.local/bin/glow-up`, or add `~/.local/bin`
  to your PATH.

## Uninstall

```sh
glow-up uninstall
glow-up uninstall --apply
```

The first command lists what would go and what would stay. `--apply` removes the
hooks, the commands and the program. Your settings, notes and saved lines stay:
delete `~/context` and `~/.config/agent-context` if you want them gone. In Codex,
a hook that came after ours moves up a place, so approve it again in `/hooks`.

## Another computer

Install there, then copy `~/context` over a connection you trust, while no agent
session runs. Copy `~/.config/agent-context/settings.json` too if your projects
lie in the same folders. Otherwise add them with `glow-up project add` under the
same names.
