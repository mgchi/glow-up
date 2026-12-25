# How do I get a second opinion from Codex inside Claude Code?

Install Glow Up and add the line `team: codex` to a prompt. Claude Code asks
Codex and weighs the answer before it settles its own.

## Set it up

You need Claude Code and Codex, both signed in.

```sh
git clone https://github.com/mgchi/glow-up.git
./glow-up/install
~/.local/bin/glow-up ask codex "Reply with one word: ready"
```

The last line makes one small real call, so you know that an answer arrives.

## Ask

Put the line in any prompt:

```text
Fix the retry bug in the upload client.
team: codex
```

It works both ways: in a Codex session, `team: claude` asks Claude, and
`team: both` asks the two of them. To have the agent ask by itself before a
decision that is hard to undo, turn that on for a project:

```sh
glow-up project add my-app ~/code/my-app --advisers on
```

You can ask without an agent too. What you type, a file and what you pipe in go
together as one question:

```sh
glow-up ask both "Is a queue or a cron job better for a nightly export of 2 million rows?"
glow-up ask claude --file question.md
git diff | glow-up ask codex "What could break here?" --effort high
```

Each answer shows as soon as it is there. When you stop the command, the calls
end too.

## What the other model gets

- The question, and nothing else: not your notes, not your files. The agent has
  to put in what the answer needs. Glow Up refuses a question that holds a
  credential or a passage of your notes.
- A session of its own that has no tools and is not kept. It cannot read or
  change a file.

The answer goes back to your agent, which decides what to do with it. A call
uses your own Claude or Codex account and can cost money.

## Models

The defaults are `claude-fable-5-2` and `gpt-6.3-astra` at `max` effort. The first
needs Claude Code 2.1.290 or newer and the second Codex 0.171.0 or newer. A call
waits 480 seconds at most. To choose another model, effort or wait:

```sh
glow-up config set ask.codex.model gpt-6-astra
glow-up config set ask.claude.effort high
glow-up config set ask.timeout 900
```

`--model`, `--effort` and `--timeout` do the same for one call.
