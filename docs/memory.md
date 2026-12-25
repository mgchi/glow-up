# What carries over

A session starts with three things: the lines you stated, your notes and the
names of the rest of your notes. `glow-up status` in a project folder shows all
of it.

## Lines you state

When you state a preference, a rule, a fact or a decision that should last,
your agent saves it in the same turn:

```sh
glow-up remember "Always run the tests with make check."
```

- **Your words.** The command looks for the line in what you typed in the last
  seven days and refuses one that is not there. Pasted and quoted text does not
  count. When the agent saves a part of a sentence, the whole one is kept beside
  it. When your line needs the conversation to make sense, the agent adds the
  rule in one sentence with `--as`, and a session gets both.
- **Where it counts.** A line belongs to the project you said it in, with every
  worktree of its repository. Say "in every project" and the agent adds
  `--everywhere`.
- **How long.** Until you take it back. Tell the agent, or run
  `glow-up forget <key>`. A line saved with the `--key` of another one takes its
  place.
- **How many.** The lines of a project and the ones for every project may hold
  14,000 characters together, and every session gets all of them. When they are
  full, the next save asks you to drop or replace one. Nothing is pushed out.

Your request and the repository's own instructions come before a saved line,
and no line grants permission for an action.

## Projects

A Git repository becomes a project when its first line is saved.
`glow-up project add` registers a folder before that, or one without Git:

```sh
glow-up project add my-app ~/code/my-app
glow-up project list
glow-up project remove my-app
```

Removing a project keeps its notes and lines. They load again when you add it
under the same name. In a folder that is no project, a session gets the lines
and notes that hold for every project.

## Notes

Notes are Markdown files you or your agent write. A session starts with these,
cut to the length shown, and with the path of each so that the agent can open
the rest:

| File | Characters |
| --- | --- |
| `~/context/local/personal.md`, for every project | 5,000 |
| `~/context/workspaces/<project>/context.md` | 2,200 |
| `playbook.md`, `decisions.md` and the end of `inbox.md` beside it | 2,200 each |
| `brief.md` beside it | 4,200 |
| Each file in the project's `context_sources` | 8,000 |

It also gets the names of `people.md` and of the files in `projects`,
`customers` and `meetings`, to open when a task needs one.

A session gets 9,500 characters as it starts and as many with its first prompt,
because Claude Code cuts a longer text. Your lines go first. When notes do not
fit, each long one is cut and says so.

## Where it is stored

Saved lines are in `~/context/local/state.sqlite3`, with what you typed in the
last seven days, which a save is checked against. Credentials are taken out
before anything is stored. [Privacy](privacy.md) says what leaves your
computer.
