# How do I make Claude Code remember my preferences across sessions?

Claude Code already remembers part of this. Its auto memory saves notes for each
repository, and `~/.claude/CLAUDE.md` holds instructions you write. Glow Up adds
your own lines, checked against what you typed, in every project and in Codex
too.

## What Claude Code does by itself

- **Instruction files.** You write `~/.claude/CLAUDE.md` for every project and a
  `CLAUDE.md` in a repository for that project. Claude reads them at the start
  of each session.
- **Auto memory.** Claude writes its own notes about your corrections and
  preferences. It is on by default in local sessions. Each repository gets its
  own notes under `~/.claude/projects/<project>/memory/`, and the first 200
  lines or 25 KB of the index load when a session starts.

[Anthropic's memory guide](https://code.claude.com/docs/en/memory) covers both.
If you work in one repository with Claude Code alone, they may be all you need.

## What Glow Up adds

- **Preferences follow you.** A line can hold for one project or for every
  project.
- **Codex gets the same lines.** What you state in Claude Code is there in your
  next Codex session.
- **Your words.** A line is saved only when you typed it, and it stays until you
  take it back.
- **Every line loads.** A session starts with all of them, up to 14,000
  characters, instead of an index to look things up in.

In [our test](../evals/README.md), a new session on Opus 5.6 followed 25 of 30
statements with Claude Code's own memory, and all 30 with Glow Up added. On Haiku
5.5 it was 54 of 90, and 84 with Glow Up. Claude Code's memory most often left out
rules about the form of a reply.

## Set it up

You need Git, [uv](https://docs.astral.sh/uv/getting-started/installation/) and
a signed-in Claude Code.

```sh
git clone https://github.com/mgchi/glow-up.git
./glow-up/install
```

Open a new session in a repository and state a preference, such as "I prefer to
reuse this project's existing components." The agent says that it saved the
line, and your next session starts with it. To see what is saved:

```sh
~/.local/bin/glow-up status
```

## Related

- [What carries over](memory.md)
- [How Glow Up compares with other memory options](compare.md)
