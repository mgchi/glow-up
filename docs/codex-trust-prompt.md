# Why does Codex keep asking me to trust this folder?

Codex asks when it has no saved decision for the folder you opened. Save one for
the repository in `~/.codex/config.toml`, and Codex starts there without the
question, in every worktree and subfolder.

## Why it asks

A repository can carry its own `.codex/` settings, hooks and rules, and those
can run code. Codex loads them only for a project you trust, so it stops at a
"Trust this folder?" screen until it has a decision.

In a Git repository, Codex saves your answer for the main checkout, which
covers its worktrees and subfolders. The question still comes back when:

- You open a repository Codex has no decision for.
- You work outside a Git repository, where an answer covers that one folder.
- An app or a script starts a session in a new repository. It waits on the
  screen until you come back.

## Fix it by hand

Add the repository's main checkout, the folder with the real `.git` directory,
to `~/.codex/config.toml` before the first session:

```toml
[projects."/path/to/repository"]
trust_level = "trusted"
```

Codex looks a folder up by its own path, then by its main checkout. OpenAI's
[configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference)
lists the setting as `projects.<path>.trust_level`.

Trust only repositories you would run code from.

## Let Glow Up save it

```sh
glow-up project add my-app /path/to/repository
```

This saves the repository and its main checkout as trusted. It never changes a
decision Codex already holds, so a folder you marked untrusted stays untrusted.
If the setting cannot be saved safely, the command prints the lines to add.

A repository that becomes a project because you stated a line there is not
trusted by that.

## Other reasons Codex stops at start

- **Hooks.** Codex asks you to approve new hooks once, in `/hooks`.
- **The update notice.** Setting `check_for_update_on_startup = false` in
  `~/.codex/config.toml` turns it off.
