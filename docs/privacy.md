# Privacy

Glow Up keeps everything on your computer and sends nothing by itself. What a
session starts with goes to the model you use, under your provider's terms.
A question you ask another model goes to that model.

## The guard

A hook looks at each call before your agent makes it. A call that stays on your
computer passes at once: reading, editing, searching, building, testing. The
guard checks the rest:

- Shell commands with a program that can send, such as `curl`, `gh`, `ssh` or
  `aws`, and code that opens a connection. A request to `localhost` passes.
- `git commit`, for what it would add, and `git push`, for the commits that no
  remote has yet.
- Every other tool, such as a web request or an MCP server.

It refuses a call that holds one of these, and names what it found:

- **A credential**: an access token, a private key, or a password with its
  name. An example does not count, nor does one that a call only signs in with,
  as in `-H "Authorization: Bearer $(cat token)"`.
- **A private file**, by its path or as an attachment. Private are your context
  folder and the files and folders a project lists in its
  [settings](settings.md#projects).
- **A passage of your notes or saved lines**: 24 words in a row or more, or 40
  characters of Chinese or Japanese.

If it is wrong about a call, run the command in a terminal of your own.

## What it cannot see

The guard lowers the risk of a leak. It is no sandbox, so review what leaves
your computer. It does not see:

- Text that is encoded, compressed, translated or put in other words.
- A program it does not know that sends something.
- A shorter passage of a note, or a private image.
- What is in a folder that a call sends whole. It does refuse one that holds your
  private folder.
- What most programs write to a file in the same call, or a file whose name a
  program prints.
- The rest of a text file after 8 MB, or of a call it cannot check within seven
  seconds. It lets that call go and tells you so.

A session with no hooks has no guard, such as one in Claude Code's safe mode, or
in Codex before you approve the hooks.

## What it lets through for you

In Claude Code the hook approves one command itself, so you are not asked about
it each time: a lone `glow-up remember`, which only saves a line you typed.

## What is stored

| Where | What | How long |
| --- | --- | --- |
| `~/context/` | Your notes and saved lines | Until you delete them |
| `~/context/local/state.sqlite3` | What you type, without the credentials found | 7 days |
| `~/.config/agent-context/guard-index.sqlite3` | Hashes of the passages in your notes, no text | Follows your notes |
| `~/.config/agent-context/backups/` | Files as they were before the installer changed them | Until you delete them |

Any program that runs as you can read these files, so protect them like the
rest of your home folder.

## Notes in Git

You may keep the context folder in a Git repository. The guard lets your agent
commit notes there, and lets it push only to a GitHub repository that `gh`
confirms is private.

To check commits you make yourself, call the guard from a Git hook:

```sh
printf '#!/bin/sh\nexec ~/.local/bin/glow-up privacy\n' > .git/hooks/pre-commit
chmod +x .git/hooks/pre-commit
```
