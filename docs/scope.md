# What Glow Up is for

A better model still cannot know what you said in another session, cannot be a
second model, and should not be the only check on what it sends. Glow Up does
those three things and stops there:

1. Give every session what you stated in earlier ones.
2. Check what leaves your computer.
3. Ask another model when you want a second opinion.

## What it leaves out

- Planning, reviewing or steering the agent's work.
- Saving what you did not state, such as summaries of sessions.
- Prompts, skills and instruction files.
- A server, an account, sync or telemetry.
- Anything that runs in the background.

The [source refresh](refresh.md) and the hand-off of
[long Conductor turns](conductor-turn-limit.md) are add-ons. Nothing of them
loads until you use them.

## Before something goes in

- Would a perfect model still need it?
- Does it help most people who use Glow Up?
- What goes out for it?

When the guard stops a call by mistake, make its rule simpler. When a rule needs
a second exception, take the rule out.

## Budgets

`./scripts/check` fails when one of these is passed. Raise one only in a pull
request of its own that says why.

| What | Most |
| --- | --- |
| Lines of code, tests aside | 5,000 |
| Milliseconds a tool call waits | 60 |
| Tokens a session pays before your own lines and notes | 800 |
| Commands | 8 |
| Settings, add-ons aside | 10 |
| Words in the README | 600 |
| Words in the privacy page | 600 |
| Python packages, add-ons aside | 0 |

One release a week is enough. A fix for a bug that loses data or leaks goes out
at once.
