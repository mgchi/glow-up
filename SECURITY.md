# Security

## Reporting a vulnerability

Use GitHub's [private vulnerability reporting](https://github.com/mgchi/glow-up/security/advisories/new)
for a way around the guard, unexpected data access, credential
exposure or any other security problem. Include the version, a small
reproduction with made-up data, what you expected and what happened.

Keep the details out of public issues until a fix is ready. Never attach real
private context, credentials, transcripts, local databases or account
configuration. If a credential leaked, revoke it with the provider: removing a
Git commit does not cancel the credential or erase copies others already have.

This project is maintained on a best-effort basis, with no guaranteed response
time. Security fixes go into the latest version.

## What to know

- What a session starts with goes to the model you use, and a question you ask
  another model goes to that one.
- The guard is one layer. It is no sandbox, and it cannot stop an agent from
  putting what it read in other words. [Privacy](docs/privacy.md) lists what it
  checks and what it cannot see.
- The installer edits your agents' settings and hooks. Read it before you run
  it, and use `--home` to try it in a folder of its own.
- The source refresh is an add-on that you turn on, with connectors you sign in
  to. Narrow what it may read first.
- Anyone who can read your files can read your notes and saved lines. Protect
  your account, your backups and the disk.
