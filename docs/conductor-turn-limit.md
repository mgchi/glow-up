# What does "Reached maximum number of turns" mean in Conductor?

Conductor starts each Claude Code chat with a cap on turns, 1,000 today, and
stops the agent when one prompt uses it up. Your next message starts with a
full budget, so reply "continue". With Glow Up installed, the agent hands long
work to a fresh turn before it reaches the cap.

## Why it happens

A turn is one step of the agent's work, roughly one tool call. A large refactor
or a long test loop can use all 1,000 on one prompt. Edits made before the stop
stay in the workspace.

Conductor passes the cap when it starts the chat. Its FAQ, troubleshooting and
agent behavior pages did not mention the cap or a setting for it when we checked
on 2026-12-16.

## Without Glow Up

- Reply "continue". The cap counts for each prompt.
- Split a large request into smaller prompts.
- Have the agent give long searches to subagents. Their turns do not count
  against the chat's cap.

## With Glow Up

```sh
git clone https://github.com/mgchi/glow-up.git
./glow-up/install
```

Restart the chat. There is nothing to set. Glow Up reads the cap from the chat's
own process and counts the tool calls of each prompt:

- With a tenth of the cap left, at 900 calls of 1,000, it refuses further calls
  and tells Claude to start a one-minute timer in the background, then to end
  the turn with a note on what is done and what comes next.
- The timer's end starts a new turn with a full budget, and Claude goes on from
  its note.
- If Claude ends the turn with no timer running, it is asked once to start one,
  so the chat does not wait for a turn that never comes.
- After 10 hand-offs in a row with no message from you, Glow Up steps aside and
  Conductor's cap counts again.

This is for the main Claude Code agent of a Conductor chat. Sessions in a
terminal, `claude -p` runs, subagents and Codex are not affected.
